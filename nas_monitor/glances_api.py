"""
nas_monitor.glances_api
-------------------------
A read-only imitation of the Glances REST API (v4), so that dashboards
which already know how to talk to Glances - Homarr's "Glances"
integration, Homepage's Glances widget - can show this NAS without
any extra software on it.

What is served (Glances field names, so existing clients just work):
  cpu, percpu, core, quicklook, mem, memswap, load, uptime, fs, network,
  system, now, version, status, sensors ([]), smart ([]), plus two
  plugins Glances itself has and that carry this panel's own data:
  raid (RAID arrays, Glances' "raid" plugin shape) and alert (the
  panel's active alerts, Glances' "alert" plugin shape).
  /api/4/all returns every plugin at once; /api/4/<plugin>/<field>
  returns one field of a dictionary plugin, as Glances does.

What is deliberately NOT here: anything that writes, any data of the
panel that Glances has no counterpart for (users, shares, SSH keys),
and the API v5 (every /api/5/... path answers 404, which makes clients
that probe v5 first fall back to v4 by themselves).

Exposure - the part that matters, because the panel runs as root:
  * The routes exist only under an internal prefix (/glances/...) and
    answer 404 to anything that did not arrive through the dedicated
    nginx listener (port 61208): nginx adds the marker header on that
    listener and strips it on the normal HTTPS one, and the panel
    itself only trusts the marker from the loopback address nginx
    connects from. See nginx/nas-monitor.conf.
  * That listener accepts private (LAN) addresses only.
  * The feature is OFF until switched on in the panel.
  * An optional password (HTTP Basic, username "nas") can be set; only
    its hash is stored and it is never returned.
"""

from __future__ import annotations

import base64
import binascii
import datetime
import os
import platform
import socket
import threading
import time
from typing import Any

from werkzeug.security import check_password_hash, generate_password_hash

from nas_monitor import errors, state_store

try:
    import psutil
except ImportError:  # pragma: no cover - psutil is a hard requirement of the app
    psutil = None

CONFIG_FILE = "glances_config.json"
PORT = 61208
API_VERSION = "4"
EMULATED_VERSION = "4.3.1"
BASIC_USER = "nas"
MARKER_HEADER = "X-Nas-Glances"
PASSWORD_MIN = 8
PASSWORD_MAX = 128
CACHE_SECONDS = 2.0

PLUGINS = (
    "alert", "core", "cpu", "fs", "load", "mem", "memswap", "network",
    "now", "percpu", "quicklook", "raid", "sensors", "smart", "system", "uptime",
)
_LOOPBACK = ("127.0.0.1", "::1")

if psutil is not None:
    # cpu_percent/cpu_times_percent report "since the previous call" - the
    # first call of a process always reads 0, so take it once here.
    psutil.cpu_percent(interval=None)
    psutil.cpu_percent(interval=None, percpu=True)
    psutil.cpu_times_percent(interval=None)

_lock = threading.Lock()
_cache: dict[str, Any] = {"at": 0.0, "data": None}
_net_prev: dict[str, Any] = {"at": None, "nics": {}}


# --------------------------------------------------------------------------
# Config (full CRUD: read, enable/disable, set/replace/clear the password)
# --------------------------------------------------------------------------


def _default_config() -> dict[str, Any]:
    return {"enabled": False, "password_hash": ""}


def load_config() -> dict[str, Any]:
    stored = state_store.load(CONFIG_FILE, default=None)
    cfg = _default_config()
    if isinstance(stored, dict):
        cfg["enabled"] = bool(stored.get("enabled", False))
        pw = stored.get("password_hash", "")
        cfg["password_hash"] = pw if isinstance(pw, str) else ""
    return cfg


def public_config() -> dict[str, Any]:
    """What the UI may see - never the password or its hash."""
    cfg = load_config()
    return {
        "enabled": cfg["enabled"],
        "password_set": bool(cfg["password_hash"]),
        "port": PORT,
        "username": BASIC_USER,
    }


def _valid_password(value: Any) -> bool:
    return (
        isinstance(value, str)
        and PASSWORD_MIN <= len(value) <= PASSWORD_MAX
        and all(ch.isprintable() for ch in value)
    )


def save_config(data: dict[str, Any]) -> dict[str, Any]:
    """Apply a partial update: "enabled" (bool), "password" (set or
    replace), "clear_password" (bool). Missing keys keep their value."""
    result: dict[str, Any] = {"success": False}
    cfg = load_config()

    if "enabled" in data:
        if not isinstance(data["enabled"], bool):
            return errors.fail(result, "glances.invalid_value", field="enabled")
        cfg["enabled"] = data["enabled"]

    clear = data.get("clear_password", False)
    if not isinstance(clear, bool):
        return errors.fail(result, "glances.invalid_value", field="clear_password")
    password = data.get("password")
    if password not in (None, ""):
        if not _valid_password(password):
            return errors.fail(result, "glances.password_invalid", min=PASSWORD_MIN, max=PASSWORD_MAX)
        cfg["password_hash"] = generate_password_hash(password)
    elif clear:
        cfg["password_hash"] = ""

    saved = state_store.save(CONFIG_FILE, cfg)
    if not saved["success"]:
        return errors.fail(result, "glances.save_failed", detail=saved.get("error") or "")
    result["success"] = True
    result["config"] = public_config()
    return result


# --------------------------------------------------------------------------
# Request gate
# --------------------------------------------------------------------------


def check_access(marker: str | None, peer: str | None, authorization: str | None) -> int | None:
    """None when the request may be served, else the HTTP status to answer.
    404 hides the API from everything that did not come through the
    dedicated listener (or while the feature is off); 401 only appears
    for a request that did, and only when a password is configured."""
    if marker != "1" or peer not in _LOOPBACK:
        return 404
    cfg = load_config()
    if not cfg["enabled"]:
        return 404
    if not cfg["password_hash"]:
        return None
    if not authorization or not authorization.lower().startswith("basic "):
        return 401
    try:
        decoded = base64.b64decode(authorization[6:].strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return 401
    user, _, password = decoded.partition(":")
    if user != BASIC_USER or not check_password_hash(cfg["password_hash"], password):
        return 401
    return None


# --------------------------------------------------------------------------
# Data (Glances v4 shapes)
# --------------------------------------------------------------------------

_SKIP_MOUNT_PREFIXES = ("/boot", "/snap", "/run", "/sys", "/proc", "/dev", "/var/lib/docker", "/var/lib/containers")


def _uptime_string(seconds: float) -> str:
    """Glances prints str(timedelta): "2:03:04" or "5 days, 3:22:11"."""
    return str(datetime.timedelta(seconds=int(seconds)))


def _cpu() -> dict[str, Any]:
    times = psutil.cpu_times_percent(interval=None)
    total = psutil.cpu_percent(interval=None)
    out: dict[str, Any] = {"total": round(total, 1)}
    for field in ("user", "system", "idle", "nice", "iowait", "irq", "softirq", "steal", "guest"):
        value = getattr(times, field, None)
        if value is not None:
            out[field] = round(value, 1)
    out["cpucore"] = psutil.cpu_count(logical=True) or 1
    out["time_since_update"] = 1
    return out


def _percpu() -> list[dict[str, Any]]:
    items = []
    for number, value in enumerate(psutil.cpu_percent(interval=None, percpu=True)):
        items.append({"key": "cpu_number", "cpu_number": number, "total": round(value, 1)})
    return items


def _core() -> dict[str, Any]:
    logical = psutil.cpu_count(logical=True) or 1
    return {"phys": psutil.cpu_count(logical=False) or logical, "log": logical}


def _mem() -> dict[str, Any]:
    m = psutil.virtual_memory()
    out = {"total": m.total, "available": m.available, "percent": round(m.percent, 1), "used": m.used, "free": m.free}
    for field in ("active", "inactive", "buffers", "cached", "shared"):
        value = getattr(m, field, None)
        if value is not None:
            out[field] = value
    return out


def _memswap() -> dict[str, Any]:
    s = psutil.swap_memory()
    return {
        "total": s.total, "used": s.used, "free": s.free, "percent": round(s.percent, 1),
        "sin": s.sin, "sout": s.sout, "time_since_update": 1,
    }


def _load() -> dict[str, Any]:
    try:
        one, five, fifteen = os.getloadavg()
    except OSError:
        one = five = fifteen = 0.0
    return {"min1": round(one, 2), "min5": round(five, 2), "min15": round(fifteen, 2),
            "cpucore": psutil.cpu_count(logical=True) or 1}


def _uptime() -> str:
    return _uptime_string(time.time() - psutil.boot_time())


def _fs() -> list[dict[str, Any]]:
    """Real, local, mounted filesystems - one row per device (the
    shortest mount point wins, so a bind mount does not list the same
    disk twice). Pseudo filesystems, boot partitions and container
    layers are left out; psutil's all=False already drops most of them."""
    by_device: dict[str, dict[str, Any]] = {}
    for part in psutil.disk_partitions(all=False):
        mount = part.mountpoint
        if not part.device.startswith("/dev/") or part.device.startswith("/dev/loop"):
            continue
        if mount != "/" and mount.startswith(_SKIP_MOUNT_PREFIXES):
            continue
        try:
            usage = psutil.disk_usage(mount)
        except OSError:
            continue
        row = {
            "device_name": part.device,
            "fs_type": part.fstype,
            "mnt_point": mount,
            "size": usage.total,
            "used": usage.used,
            "free": usage.free,
            "percent": round(usage.percent, 1),
            "key": "mnt_point",
        }
        known = by_device.get(part.device)
        if known is None or len(mount) < len(known["mnt_point"]):
            by_device[part.device] = row
    return sorted(by_device.values(), key=lambda r: r["mnt_point"])


def _network() -> list[dict[str, Any]]:
    from nas_monitor import network  # local: keep the module importable on its own

    now = time.monotonic()
    counters = psutil.net_io_counters(pernic=True) or {}
    try:
        stats = psutil.net_if_stats()
    except OSError:
        stats = {}
    previous_at = _net_prev["at"]
    elapsed = max(now - previous_at, 0.001) if previous_at is not None else None
    rows = []
    for name, c in sorted(counters.items()):
        if name == "lo" or network.is_container_interface(name):
            continue
        before = _net_prev["nics"].get(name)
        if before is not None and elapsed is not None:
            d_recv = max(c.bytes_recv - before[0], 0)
            d_sent = max(c.bytes_sent - before[1], 0)
            since = round(elapsed, 3)
        else:
            d_recv = d_sent = 0
            since = 1
        st = stats.get(name)
        rows.append({
            "interface_name": name,
            "alias": None,
            "bytes_recv": d_recv,
            "bytes_sent": d_sent,
            "bytes_all": d_recv + d_sent,
            "bytes_recv_gauge": c.bytes_recv,
            "bytes_sent_gauge": c.bytes_sent,
            "bytes_all_gauge": c.bytes_recv + c.bytes_sent,
            "bytes_recv_rate_per_sec": round(d_recv / since),
            "bytes_sent_rate_per_sec": round(d_sent / since),
            "bytes_all_rate_per_sec": round((d_recv + d_sent) / since),
            "speed": int(st.speed) * 1_000_000 if st and st.speed else 0,
            "is_up": bool(st.isup) if st else True,
            "time_since_update": since,
            "key": "interface_name",
        })
    _net_prev["at"] = now
    _net_prev["nics"] = {n: (c.bytes_recv, c.bytes_sent) for n, c in counters.items()}
    return rows


def _system() -> dict[str, Any]:
    distro = ""
    try:
        info = platform.freedesktop_os_release()
        distro = info.get("PRETTY_NAME", "")
    except (OSError, AttributeError):
        pass
    kernel = platform.release()
    return {
        "os_name": platform.system(),
        "hostname": socket.gethostname(),
        "platform": "64bit" if platform.machine().endswith("64") else platform.machine(),
        "linux_distro": distro,
        "os_version": kernel,
        "hr_name": f"{distro} / Linux {kernel}" if distro else f"Linux {kernel}",
    }


def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _raid() -> dict[str, Any]:
    """Glances' raid plugin: {"md0": {status, type, components, config,
    available, used}}, plus this panel's own health verdict."""
    from nas_monitor import monitor

    out: dict[str, Any] = {}
    for arr in monitor.get_raid_arrays():
        devices = arr.get("devices") or []
        components = {}
        for dev in devices:
            path = dev.get("device") or ""
            role = dev.get("role") or ""
            components[os.path.basename(path) or "?"] = int(role) if role.isdigit() else -1
        working = arr.get("working_devices") or 0
        expected = arr.get("expected_devices") or len(devices)
        out[arr["name"]] = {
            "status": "active" if arr.get("active") else "inactive",
            "type": arr.get("level") or "unknown",
            "components": components,
            "config": "U" * working + "_" * max(expected - working, 0),
            "available": working,
            "used": expected,
            "health": arr.get("health") or "unknown",
            "progress_action": arr.get("progress_action"),
            "progress_percent": arr.get("progress_percent"),
        }
    return out


_ALERT_STATE = {"critical": "CRITICAL", "warning": "WARNING", "info": "CAREFUL"}


def _alert() -> list[dict[str, Any]]:
    from nas_monitor import alerts

    rows = []
    for a in alerts.get_overview(history_limit=0)["active"]:
        try:
            begin = int(datetime.datetime.fromisoformat(a["since"]).timestamp())
        except (KeyError, TypeError, ValueError):
            begin = int(time.time())
        rows.append({
            "begin": begin,
            "end": -1,
            "state": _ALERT_STATE.get(a.get("severity"), "CAREFUL"),
            "type": a.get("kind", ""),
            "desc": f"{a.get('kind', '')}: {a.get('subject', '')}".rstrip(": "),
            "sort": "",
            "acked": bool(a.get("acked")),
            "key": a.get("key", ""),
        })
    return rows


def _quicklook() -> dict[str, Any]:
    cpu = _cpu()
    mem = _mem()
    swap = _memswap()
    load = _load()
    return {
        "cpu": cpu["total"], "mem": mem["percent"], "swap": swap["percent"],
        "load": round(load["min1"] / max(load["cpucore"], 1) * 100, 1),
        "cpu_name": platform.processor() or "CPU", "cpu_hz_current": 0, "cpu_hz": 0,
        "percpu": [{"key": "cpu_number", "cpu_number": r["cpu_number"], "total": r["total"]} for r in _percpu()],
    }


_BUILDERS = {
    "alert": _alert, "core": _core, "cpu": _cpu, "fs": _fs, "load": _load, "mem": _mem,
    "memswap": _memswap, "network": _network, "now": _now, "percpu": _percpu,
    "quicklook": _quicklook, "raid": _raid, "sensors": lambda: [], "smart": lambda: [],
    "system": _system, "uptime": _uptime,
}


def _collect() -> dict[str, Any]:
    """Every plugin; one failing plugin degrades to an empty value
    instead of taking the whole answer down."""
    data: dict[str, Any] = {}
    for name in PLUGINS:
        try:
            data[name] = _BUILDERS[name]()
        except Exception:
            data[name] = {} if name in ("cpu", "mem", "memswap", "load", "core", "system", "raid", "quicklook") else \
                ("" if name in ("uptime", "now") else [])
    return data


def snapshot() -> dict[str, Any] | None:
    """All plugins, cached for CACHE_SECONDS so that several widgets (or
    several dashboards) polling at once cost one sampling pass."""
    if psutil is None:
        return None
    with _lock:
        now = time.monotonic()
        if _cache["data"] is None or now - _cache["at"] > CACHE_SECONDS:
            _cache["data"] = _collect()
            _cache["at"] = now
        return _cache["data"]


def reset_cache() -> None:
    with _lock:
        _cache["data"] = None
        _cache["at"] = 0.0
        _net_prev["at"] = None
        _net_prev["nics"] = {}


def answer(path: str) -> tuple[Any, int]:
    """Body and status for a path below /api/4/ (no leading slash):
    "cpu", "all", "pluginslist", "status", "version", "mem/percent"."""
    parts = [p for p in path.strip("/").split("/") if p]
    if not parts or len(parts) > 2:
        return {"error": "not found"}, 404
    name = parts[0]
    if name == "status":
        return {"status": "ok", "version": EMULATED_VERSION}, 200
    if name == "version":
        return EMULATED_VERSION, 200
    if name == "pluginslist":
        return list(PLUGINS), 200
    snap = snapshot()
    if snap is None:
        return {"error": "psutil missing"}, 503
    if name == "all":
        return (snap, 200) if len(parts) == 1 else ({"error": "not found"}, 404)
    if name not in snap:
        return {"error": "not found"}, 404
    value = snap[name]
    if len(parts) == 1:
        return value, 200
    field = parts[1]
    if isinstance(value, dict) and field in value:
        return {field: value[field]}, 200
    return {"error": "not found"}, 404
