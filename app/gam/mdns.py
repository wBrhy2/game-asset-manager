"""Per-instance mDNS advertisement (docs/PLAN.md §23).

Distributable premise: the compose stack advertises its own LAN name with
no host configuration. The app container lives on the Docker bridge,
where link-local multicast (224.0.0.251) cannot cross to the LAN, so the
announcement is a tiny companion service in the SAME image, on host
networking, running ``python -m gam.mdns``. It advertises:

- service record ``GAM-<instance>._http._tcp.local.`` (browsable), and
- host record ``gam-<instance>.local`` whose A record zeroconf fills with
  the host's own LAN addresses (automatic once on host networking;
  GAM_ADVERTISE_ADDR overrides for exotic setups).

The instance label is the compose project/stack name (GAM_NAME env), so a
second stack spun up as ``gam17`` becomes ``gam-gam17.local:8421`` with no
source change. Advertising is ON by default (LAN-only posture) and never
fatal: any mDNS failure logs and the container idles on purpose (compose
restart loops would be worse than a quiet name).

Roles (GAM_MDNS_ROLE):
  unset / "sidecar"  the app process does NOT announce; this module's
                     main() (the mdns service) does
  "self"             single-container host-network installs: the app
                     announces from its own lifespan instead

Env (read once at startup):
  GAM_MDNS            ``off``/``0``/``false`` disables (default on)
  GAM_NAME            instance label (compose passes COMPOSE_PROJECT_NAME)
  GAM_MDNS_PORT       host port the LAN reaches (default 8420; compose
                      keeps it in sync with the literal port mapping)
  GAM_ADVERTISE_ADDR  optional fixed IPv4 for the A record

python-zeroconf's synchronous register API raises EventLoopBlocked when
the calling thread runs an asyncio loop, so the whole lifecycle lives on
a dedicated worker thread with no loop.
"""
import ipaddress
import logging
import os
import re
import signal
import socket
import threading

log = logging.getLogger("gam.mdns")

SERVICE_TYPE = "_http._tcp.local."
REGISTER_WAIT_S = 15          # ceiling for the worker to finish probing

_state: dict = {"enabled": False}
_ready = threading.Event()
_quit = threading.Event()
_lock = threading.Lock()
_thread = None


def sanitize_instance(raw: str) -> str:
    """DNS-SD instance label: printable, no dots-fragility, <= 63 chars."""
    name = re.sub(r"[^0-9A-Za-z _-]", "-", (raw or "").strip())
    name = re.sub(r"\s+", "-", name).strip("-.")
    return name[:63] or "gam"


def build_spec(env: dict | None = None) -> dict:
    """Pure record shape from the environment (unit-testable)."""
    e = os.environ if env is None else env
    inst = sanitize_instance(e.get("GAM_NAME", "gam"))
    try:
        port = int(e.get("GAM_MDNS_PORT") or 8420)
    except ValueError:
        port = 8420
    port = max(1, min(port, 65535))
    # DNS labels are 63 chars: 4 are the gam- prefix, so the label caps at 59
    base = re.sub(r"[^a-z0-9-]", "-", inst.lower()).strip("-")[:59]
    host = f"gam-{base or 'gam'}"
    addr = (e.get("GAM_ADVERTISE_ADDR") or "").strip()
    enabled = e.get("GAM_MDNS", "on").lower() not in ("off", "0", "false")
    return {
        "enabled": enabled,
        "service_name": f"GAM-{inst}",
        "server_host": f"{host}.local",
        "port": port,
        "addr": addr or None,
        "url": f"http://{host}.local:{port}" if enabled else None,
        "role": e.get("GAM_MDNS_ROLE", "sidecar").lower(),
    }


def _lan_ip() -> str | None:
    """The host's LAN IPv4 (the default-route interface). A UDP connect()
    sends nothing; it just asks the kernel which source address an outbound
    packet would use, so we announce on the real NIC instead of the ~30
    docker/proxmox bridge interfaces a host-network container otherwise
    joins (which exhausts net.ipv4.igmp_max_memberships and silently drops
    the mDNS multicast-group join on enp5s0 - PLAN §23)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def _worker(spec: dict) -> None:
    """Runs on a thread with NO asyncio loop: owns the Zeroconf instance.
    Registers, then blocks on _quit and tears down. Writes results to
    _state (guarded by _ready/_lock)."""
    from zeroconf import ServiceInfo, Zeroconf

    zc = info = None
    try:
        ip = spec["addr"] or _lan_ip()
        if ip:
            packed = ipaddress.ip_address(ip).packed
            # bind zeroconf to the single LAN interface too, not just the
            # A record: the interface choice is what limits multicast joins
            info = ServiceInfo(
                SERVICE_TYPE,
                f'{spec["service_name"]}.{SERVICE_TYPE}',
                addresses=[packed],
                port=spec["port"],
                server=spec["server_host"] + ".",
                properties={"path": "/", "type": "gam"},
            )
            zc = Zeroconf(interfaces=[ip])
        else:
            # no default route found: announce without an explicit A record
            # and let zeroconf use its own interface detection
            log.info("no LAN address resolved: announcing service-only")
            info = ServiceInfo(
                SERVICE_TYPE,
                f'{spec["service_name"]}.{SERVICE_TYPE}',
                addresses=None,
                port=spec["port"],
                server=spec["server_host"] + ".",
                properties={"path": "/", "type": "gam"},
            )
            zc = Zeroconf()
        zc.register_service(info)
        with _lock:
            _state["running"] = True
        _ready.set()          # result known; caller may proceed
        log.info("mDNS: %s (%s:%d)", spec["service_name"],
                 spec["server_host"], spec["port"])
        _quit.wait()
    except Exception as exc:  # noqa: BLE001 - never fatal by design
        with _lock:
            _state["running"] = False
            _state["error"] = f"{type(exc).__name__}: {exc}"[:200]
        _ready.set()
        log.warning("mDNS advertisement failed (%s); running without it",
                    _state.get("error"))
    finally:
        # teardown on the owning thread
        try:
            if zc is not None and info is not None:
                zc.unregister_service(info)
        except Exception:  # noqa: BLE001
            pass
        try:
            if zc is not None:
                zc.close()
        except Exception:  # noqa: BLE001
            pass
        with _lock:
            _state["running"] = False


def start(env: dict | None = None) -> dict | None:
    """Kick off the announcement on its own thread. Never raises: mDNS is
    a courtesy. Waits REGISTER_WAIT_S for the probe result so callers get
    a truthful state, then returns regardless (slow networks settle)."""
    global _thread, _state
    spec = build_spec(env)
    with _lock:
        _state = dict(spec)
    if not spec["enabled"]:
        log.info("mDNS advertisement disabled (GAM_MDNS)")
        return None
    _quit.clear()
    _ready.clear()
    _thread = threading.Thread(target=_worker, args=(spec,),
                               name="gam-mdns", daemon=True)
    _thread.start()
    _ready.wait(REGISTER_WAIT_S)
    with _lock:
        return dict(_state)


def stop(timeout: float = 8.0) -> None:
    global _thread
    t = _thread
    if t is not None and t.is_alive():
        _quit.set()
        t.join(timeout)
    _thread = None


def start_app_if_self() -> None:
    """App-lifespan hook: the app process only announces itself in
    ``GAM_MDNS_ROLE=self`` installs; with the standard sidecar service it
    stays silent (double registration = NonUniqueName collisions)."""
    if build_spec().get("role") == "self":
        start()


def publish_info() -> dict:
    """Shape for /api/meta. Declarative from env: the mdns sidecar - not
    this process - owns the live registration, so the app reports the
    intended announcement, plus its role."""
    spec = build_spec()
    out = {k: spec[k] for k in
           ("enabled", "service_name", "server_host", "port", "url", "role")}
    if out["role"] == "self":
        out["running"] = bool(_state.get("running"))
    return out


# ------------------------------------------------------------- announcer entry
def main() -> int:
    """``python -m gam.mdns``: the compose mdns sidecar's whole job."""
    logging.basicConfig(level=logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")
    done = threading.Event()

    def _sig(signo, _frame):
        log.info("signal %s: shutting down advertisement", signo)
        done.set()

    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)
    state = start()
    if state is not None and not state.get("running"):
        log.warning("announcer degraded; idling so the stack stays honest")
    done.wait()
    stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
