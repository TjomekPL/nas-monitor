"""
nas_monitor.scheduler
-----------------------
Scheduled tasks, run by systemd timers (so they fire even while the
dashboard is stopped, and a task that was due while the NAS was off runs
at the next boot: Persistent=true).

Task kinds:
  rsync    copy/mirror one directory into another (either side may be on a
           remote mount). Optionally wrapped in a remote-server routine:
           wake it with Wake-on-LAN, wait for it, mount its disk, sync,
           unmount, and shut it down again - but only if this task was the
           one that woke it (a machine somebody else was using stays on).
  command  an arbitrary shell command, as root.
  system   scrub of a RAID array, a SMART self-test, or a restart.

Every task is a record in tasks.json (full CRUD) plus a pair of units,
nas-monitor-task-<id>.service/.timer, generated from it. The service runs
`python -m nas_monitor.task_runner <id>`, which executes the task under a
per-task lock and appends the outcome to task_run_<id>.json (last 20
runs, output tail included). A failed last run raises an alert
(alerts.py), which clears itself after the next successful run.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import secrets
import sys
import threading
import time
from typing import Any

from nas_monitor import errors, remote_mounts, remote_power, shutdown_setup, state_store, system_tools

CONFIG_FILE = "tasks.json"
RUN_FILE_PREFIX = "task_run_"
UNIT_DIR = "/etc/systemd/system"
UNIT_PREFIX = "nas-monitor-task-"
MAX_TASKS = 50
MAX_RUNS = 20
OUTPUT_TAIL_CHARS = 8000

KINDS = ("rsync", "rsync_set", "command", "system")
SCHEDULE_TYPES = ("once", "hourly", "daily", "weekly", "monthly")
SYSTEM_ACTIONS = ("scrub", "smart_test", "reboot")
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
DEFAULT_TIMEOUT_MINUTES = {"rsync": 720, "rsync_set": 1440, "command": 60, "system": 10}
MAX_ITEMS = 40
MAX_TIMEOUT_MINUTES = 2880

PROTECTED_DEST_EXACT = {"/", "/etc", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/boot", "/var", "/proc", "/sys",
                        "/dev", "/run", "/root", "/home", "/opt", "/mnt", "/srv", "/tmp"}
PROTECTED_DEST_PREFIX = ("/etc/", "/usr/", "/bin/", "/sbin/", "/lib/", "/lib64/", "/boot/", "/proc/", "/sys/",
                         "/dev/", "/run/", "/opt/nas-monitor")

_ID_RE = re.compile(r"^[0-9a-f]{12}$")
_PATH_RE = re.compile(r"^/[^\x00-\x1f]*$")
_SSH_USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,31}$")
_ARRAY_RE = re.compile(r"^md\d+$")
_DEVICE_RE = re.compile(r"^(sd[a-z]{1,2}|nvme\d+n\d+|vd[a-z]|hd[a-z])$")

_lock = threading.RLock()


# --------------------------------------------------------------------------
# storage
# --------------------------------------------------------------------------


def _load() -> list[dict[str, Any]]:
    stored = state_store.load(CONFIG_FILE, default=None)
    items = stored.get("tasks") if isinstance(stored, dict) else None
    return [t for t in items if isinstance(t, dict) and _ID_RE.match(str(t.get("id", "")))] if isinstance(items, list) else []


def _save(tasks: list[dict[str, Any]]) -> dict[str, Any]:
    return state_store.save(CONFIG_FILE, {"tasks": tasks})


def get_task(task_id: str) -> dict[str, Any] | None:
    return next((t for t in _load() if t["id"] == task_id), None)


def run_file(task_id: str) -> str:
    return f"{RUN_FILE_PREFIX}{task_id}.json"


def load_runs(task_id: str) -> list[dict[str, Any]]:
    stored = state_store.load(run_file(task_id), default=None)
    runs = stored.get("runs") if isinstance(stored, dict) else None
    return [r for r in runs if isinstance(r, dict)] if isinstance(runs, list) else []


# --------------------------------------------------------------------------
# validation
# --------------------------------------------------------------------------


def _bad(result: dict[str, Any], field: str) -> dict[str, Any]:
    return errors.fail(result, "tasks.invalid_value", field=field)


def _text(value: Any, max_len: int) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if value and len(value) <= max_len and value.isprintable() else None


def _int_in(value: Any, low: int, high: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        return None
    return value


def _clean_path(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if len(value) > 1024 or not _PATH_RE.match(value):
        return None
    value = value.rstrip("/") or "/"
    if os.path.normpath(value) != value or ".." in value.split("/"):
        return None
    return value


def _inside(path: str, parent: str) -> bool:
    return path == parent or path.startswith(parent.rstrip("/") + "/")


def _validate_schedule(raw: Any) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(raw, dict) or raw.get("type") not in SCHEDULE_TYPES:
        return None, "schedule"
    kind = raw["type"]
    minute = _int_in(raw.get("minute", 0), 0, 59)
    if minute is None:
        return None, "schedule.minute"
    out: dict[str, Any] = {"type": kind, "minute": minute}
    if kind == "once":
        date = raw.get("date")
        try:
            if not isinstance(date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
                raise ValueError
            datetime.date.fromisoformat(date)
        except ValueError:
            return None, "schedule.date"
        out["date"] = date
    if kind != "hourly":
        hour = _int_in(raw.get("hour"), 0, 23)
        if hour is None:
            return None, "schedule.hour"
        out["hour"] = hour
    if kind == "weekly":
        weekday = _int_in(raw.get("weekday"), 0, 6)
        if weekday is None:
            return None, "schedule.weekday"
        out["weekday"] = weekday
    if kind == "monthly":
        day = _int_in(raw.get("day"), 1, 28)
        if day is None:
            return None, "schedule.day"
        out["day"] = day
    return out, None


def _validate_wake(raw: dict[str, Any], defaults: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """mac / boot_timeout / shutdown (+ ssh login) - shared by both modes.
    An empty MAC means "do not wake it, it has to be running already"."""
    result: dict[str, Any] = {"success": False}
    mac_raw = raw.get("mac")
    if mac_raw in (None, ""):
        mac = ""
    else:
        mac = remote_power.normalize_mac(mac_raw)
        if mac is None:
            return None, _bad(result, "remote.mac")
    boot_timeout = _int_in(raw.get("boot_timeout", 300), 30, 1800)
    if boot_timeout is None:
        return None, _bad(result, "remote.boot_timeout")
    shutdown = raw.get("shutdown", True)
    if not isinstance(shutdown, bool):
        return None, _bad(result, "remote.shutdown")
    shutdown = shutdown and bool(mac)   # only a server that we wake is ever shut down
    out: dict[str, Any] = {"mac": mac, "boot_timeout": boot_timeout, "shutdown": shutdown}
    if shutdown:
        user = raw.get("ssh_user", defaults.get("ssh_user"))
        if not isinstance(user, str) or not _SSH_USER_RE.match(user):
            return None, _bad(result, "remote.ssh_user")
        port = _int_in(raw.get("ssh_port", defaults.get("ssh_port", 22)), 1, 65535)
        if port is None:
            return None, _bad(result, "remote.ssh_port")
        key_user = raw.get("ssh_key_user", defaults.get("ssh_key_user", remote_mounts.DEFAULT_SSH_KEY_USER))
        if not isinstance(key_user, str) or not _SSH_USER_RE.match(key_user):
            return None, _bad(result, "remote.ssh_key_user")
        command = raw.get("shutdown_command", defaults.get("shutdown_command", shutdown_setup.DEFAULT_COMMAND))
        if not shutdown_setup.valid_command(command):
            return None, _bad(result, "remote.shutdown_command")
        system = raw.get("shutdown_system", defaults.get("shutdown_system", "linux"))
        if system not in shutdown_setup.SYSTEMS:
            return None, _bad(result, "remote.shutdown_system")
        out.update({"ssh_user": user, "ssh_port": port, "ssh_key_user": key_user,
                    "shutdown_command": command, "shutdown_system": system})
    return out, None


def _validate_remote(raw: Any, source: str, dest: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Remote disk saved in the Remote disks tab (mount_id mode)."""
    result: dict[str, Any] = {"success": False}
    if raw in (None, False) or (isinstance(raw, dict) and not raw.get("enabled", True)):
        return None, None
    if not isinstance(raw, dict):
        return None, _bad(result, "remote")
    mount = remote_mounts.get_mount(raw.get("mount_id")) if isinstance(raw.get("mount_id"), str) else None
    if mount is None:
        return None, errors.fail(result, "tasks.remote_mount_missing")
    wake, err = _validate_wake(raw, mount)
    if err:
        return None, err
    if not (_inside(source, mount["mountpoint"]) or _inside(dest, mount["mountpoint"])):
        return None, errors.fail(result, "tasks.paths_outside_mount", mountpoint=mount["mountpoint"])
    return {"mount_id": mount["id"], **wake}, None


def _clean_subpath(value: Any) -> str | None:
    """A folder inside a share: "" (its root) or "/a/b"."""
    if value is None:
        return ""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if value in ("", "/"):
        return ""
    return _clean_path("/" + value.lstrip("/"))


def _validate_endpoint_remote(raw: dict[str, Any], existing_remote: dict[str, Any] | None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """A remote location used only for the length of a run (endpoint mode).
    Returns the record without the password (that goes to a credentials file)."""
    result: dict[str, Any] = {"success": False}
    side = raw.get("side")
    if side not in ("source", "dest"):
        return None, _bad(result, "remote.side")
    old_endpoint = (existing_remote or {}).get("endpoint")
    endpoint, err = remote_mounts.validate_endpoint(raw.get("endpoint"), old_endpoint)
    if err:
        return None, err
    password = raw["endpoint"].get("password") if isinstance(raw.get("endpoint"), dict) else None
    if password is not None and (not isinstance(password, str) or not remote_mounts.endpoint_password_ok(password)):
        return None, _bad(result, "remote.password")
    wake, err = _validate_wake(raw, endpoint)
    if err:
        return None, err
    return {"endpoint": endpoint, "side": side, **wake}, None


def _validate_set(remote_raw: Any, items_raw: Any, existing: dict[str, Any] | None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """One server, many shares (kind "rsync_set"): the server is described once (address,
    credentials, wake / shutdown), every row of the table is one share with its own folder,
    mirror switch and excludes. Returns ({"remote": ..., "items": [...]}, None)."""
    result: dict[str, Any] = {"success": False}
    if not (isinstance(remote_raw, dict) and isinstance(remote_raw.get("endpoint"), dict)):
        return None, _bad(result, "remote")
    if not isinstance(items_raw, list) or not items_raw or len(items_raw) > MAX_ITEMS:
        return None, _bad(result, "items")
    side = remote_raw.get("side")
    if side not in ("source", "dest"):
        return None, _bad(result, "remote.side")
    if not all(isinstance(i, dict) for i in items_raw):
        return None, _bad(result, "items")
    raw_ep = {k: v for k, v in remote_raw["endpoint"].items() if k not in ("password", "clear_password")}
    old_endpoint = ((existing or {}).get("remote") or {}).get("endpoint")
    items: list[dict[str, Any]] = []
    seen_remote: set[tuple[str, str]] = set()
    seen_local: set[str] = set()
    used_ids: set[str] = set()
    for n, raw in enumerate(items_raw):
        where = f"items.{n}."
        checked, err = remote_mounts.validate_endpoint({**raw_ep, "remote_path": raw.get("remote_path")}, old_endpoint)
        if err:
            return None, _bad(result, where + "remote_path")
        remote_path = checked["remote_path"]
        subpath = _clean_subpath(raw.get("subpath"))
        if subpath is None:
            return None, _bad(result, where + "subpath")
        local = _clean_path(raw.get("local"))
        if local is None or (side == "dest" and local == "/"):
            return None, _bad(result, where + "local")
        if side == "source" and (local in PROTECTED_DEST_EXACT or local.startswith(PROTECTED_DEST_PREFIX)):
            return None, errors.fail(result, "tasks.dest_protected", dest=local)
        delete = raw.get("delete", False)
        enabled = raw.get("enabled", True)
        if not isinstance(delete, bool):
            return None, _bad(result, where + "delete")
        if not isinstance(enabled, bool):
            return None, _bad(result, where + "enabled")
        excludes = raw.get("excludes", [])
        if (not isinstance(excludes, list) or len(excludes) > 50 or any(_text(e, 200) is None for e in excludes)):
            return None, _bad(result, where + "excludes")
        if (remote_path, subpath) in seen_remote or local in seen_local:
            return None, errors.fail(result, "tasks.duplicate_item", item=n + 1)
        seen_remote.add((remote_path, subpath))
        seen_local.add(local)
        item_id = raw.get("id")
        if not (isinstance(item_id, str) and re.match(r"^[0-9a-f]{8}$", item_id)) or item_id in used_ids:
            item_id = secrets.token_hex(4)
        used_ids.add(item_id)
        items.append({"id": item_id, "remote_path": remote_path, "subpath": subpath, "local": local,
                      "delete": delete, "enabled": enabled, "excludes": [e.strip() for e in excludes]})
    remote, err = _validate_endpoint_remote({**remote_raw, "endpoint": {**remote_raw["endpoint"], "remote_path": items[0]["remote_path"]}},
                                            existing.get("remote") if existing else None)
    if err:
        return None, err
    remote["endpoint"] = {k: v for k, v in remote["endpoint"].items() if k != "remote_path"}
    return {"remote": remote, "items": items}, None


def _validate(data: dict[str, Any], existing: dict[str, Any] | None, others: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    result: dict[str, Any] = {"success": False}
    base = dict(existing or {})

    def pick(key: str, default: Any = None) -> Any:
        return data[key] if key in data else base.get(key, default)

    rec: dict[str, Any] = {}
    name = _text(pick("name"), 60)
    if name is None:
        return None, _bad(result, "name")
    if any(o["name"].lower() == name.lower() for o in others):
        return None, errors.fail(result, "tasks.name_taken", name=name)
    rec["name"] = name

    enabled = pick("enabled", True)
    if not isinstance(enabled, bool):
        return None, _bad(result, "enabled")
    rec["enabled"] = enabled

    kind = pick("kind")
    if kind not in KINDS:
        return None, _bad(result, "kind")
    rec["kind"] = kind

    schedule, bad = _validate_schedule(pick("schedule"))
    if schedule is None:
        return None, _bad(result, bad or "schedule")
    rec["schedule"] = schedule
    if enabled and schedule["type"] == "once" and once_due(schedule) <= datetime.datetime.now():
        return None, errors.fail(result, "tasks.once_in_past")

    timeout = _int_in(pick("timeout_minutes", DEFAULT_TIMEOUT_MINUTES[kind]), 1, MAX_TIMEOUT_MINUTES)
    if timeout is None:
        return None, _bad(result, "timeout_minutes")
    rec["timeout_minutes"] = timeout

    if kind == "rsync":
        remote_raw = pick("remote")
        endpoint_mode = isinstance(remote_raw, dict) and isinstance(remote_raw.get("endpoint"), dict)
        if endpoint_mode:
            remote, err = _validate_endpoint_remote(remote_raw, base.get("remote"))
            if err:
                return None, err
            side = remote["side"]
            subpath = _clean_subpath(pick(side))
            if subpath is None:
                return None, _bad(result, side)
            other = "dest" if side == "source" else "source"
            local = _clean_path(pick(other))
            if local is None or (other == "source" and local == "/"):
                return None, _bad(result, other)
            if other == "dest" and (local in PROTECTED_DEST_EXACT or local.startswith(PROTECTED_DEST_PREFIX)):
                return None, errors.fail(result, "tasks.dest_protected", dest=local)
            source, dest = (subpath, local) if side == "source" else (local, subpath)
        else:
            source, dest = _clean_path(pick("source")), _clean_path(pick("dest"))
            if source is None or source == "/":
                return None, _bad(result, "source")
            if dest is None:
                return None, _bad(result, "dest")
            if dest in PROTECTED_DEST_EXACT or dest.startswith(PROTECTED_DEST_PREFIX):
                return None, errors.fail(result, "tasks.dest_protected", dest=dest)
            if source == dest or _inside(dest, source) or _inside(source, dest):
                return None, errors.fail(result, "tasks.paths_overlap")
        delete = pick("delete", False)
        if not isinstance(delete, bool):
            return None, _bad(result, "delete")
        excludes = pick("excludes", [])
        if (not isinstance(excludes, list) or len(excludes) > 50
                or any(_text(e, 200) is None for e in excludes)):
            return None, _bad(result, "excludes")
        rec.update({"source": source, "dest": dest, "delete": delete, "excludes": [e.strip() for e in excludes]})
        if not endpoint_mode:
            remote, err = _validate_remote(remote_raw, source, dest)
            if err:
                return None, err
        rec["remote"] = remote
    elif kind == "rsync_set":
        checked, err = _validate_set(pick("remote"), pick("items"), base if existing else None)
        if err:
            return None, err
        stop = pick("stop_on_error", False)
        if not isinstance(stop, bool):
            return None, _bad(result, "stop_on_error")
        rec.update({"remote": checked["remote"], "items": checked["items"], "stop_on_error": stop})
    elif kind == "command":
        command = pick("command")
        if not isinstance(command, str) or not command.strip() or len(command) > 2000 or "\x00" in command:
            return None, _bad(result, "command")
        rec["command"] = command.strip()
    else:
        action = pick("action")
        if action not in SYSTEM_ACTIONS:
            return None, _bad(result, "action")
        rec["action"] = action
        if action == "scrub":
            array = pick("array")
            if not isinstance(array, str) or not _ARRAY_RE.match(array):
                return None, _bad(result, "array")
            rec["array"] = array
        elif action == "smart_test":
            device = pick("device")
            if not isinstance(device, str) or not _DEVICE_RE.match(device):
                return None, _bad(result, "device")
            test = pick("test", "short")
            if test not in ("short", "long"):
                return None, _bad(result, "test")
            rec.update({"device": device, "test": test})
    return rec, None


# --------------------------------------------------------------------------
# systemd units
# --------------------------------------------------------------------------


def on_calendar(schedule: dict[str, Any]) -> str:
    minute = f"{schedule['minute']:02d}"
    if schedule["type"] == "hourly":
        return f"*-*-* *:{minute}:00"
    clock = f"{schedule['hour']:02d}:{minute}:00"
    if schedule["type"] == "once":
        return f"{schedule['date']} {clock}"
    if schedule["type"] == "daily":
        return f"*-*-* {clock}"
    if schedule["type"] == "weekly":
        return f"{WEEKDAYS[schedule['weekday']]} *-*-* {clock}"
    return f"*-*-{schedule['day']:02d} {clock}"


def once_due(schedule: dict[str, Any]) -> datetime.datetime:
    """Local date and time a one-off schedule is set for."""
    return datetime.datetime.fromisoformat(f"{schedule['date']}T{schedule['hour']:02d}:{schedule['minute']:02d}:00")


def finish_once(task_id: str) -> None:
    """A one-off task is spent once its time has come: switch it off so the
    timer is gone and it is not offered as "next run" any more. A manual
    "run now" before the set time leaves it armed."""
    task = get_task(task_id)
    if not task or task["schedule"]["type"] != "once" or not task.get("enabled", True):
        return
    if once_due(task["schedule"]) <= datetime.datetime.now() + datetime.timedelta(minutes=1):
        update(task_id, {"enabled": False})


def unit_names(task_id: str) -> tuple[str, str]:
    return f"{UNIT_PREFIX}{task_id}.service", f"{UNIT_PREFIX}{task_id}.timer"


def _app_dir() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def service_text(task_id: str) -> str:
    return (
        "[Unit]\n"
        f"Description=nas-monitor scheduled task {task_id}\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"WorkingDirectory={_app_dir()}\n"
        f"ExecStart={sys.executable} -m nas_monitor.task_runner {task_id}\n"
        "TimeoutStartSec=infinity\n"
        "TimeoutStopSec=300\n"
    )


def timer_text(task: dict[str, Any]) -> str:
    return (
        "[Unit]\n"
        f"Description=nas-monitor scheduled task {task['id']} (timer)\n\n"
        "[Timer]\n"
        f"OnCalendar={on_calendar(task['schedule'])}\n"
        "Persistent=true\n"
        "AccuracySec=1s\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )


def _systemctl(*args: str, timeout: int = 30) -> tuple[int, str, str]:
    return system_tools.run(["systemctl", *args], timeout=timeout)


def _write_unit(name: str, text: str) -> None:
    os.makedirs(UNIT_DIR, exist_ok=True)
    path = os.path.join(UNIT_DIR, name)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        fh.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def apply_units(task: dict[str, Any]) -> dict[str, Any]:
    """Write both units from the record and enable/disable the timer."""
    result: dict[str, Any] = {"success": False}
    service, timer = unit_names(task["id"])
    try:
        _write_unit(service, service_text(task["id"]))
        _write_unit(timer, timer_text(task))
    except OSError as exc:
        return errors.io_failed(result, exc, UNIT_DIR)
    _systemctl("daemon-reload")
    if task["enabled"]:
        code, out, err = _systemctl("enable", "--now", timer)
        # a changed schedule of an already-active timer needs a restart to take effect
        _systemctl("restart", timer)
    else:
        code, out, err = _systemctl("disable", "--now", timer)
    if code != 0:
        return errors.fail(result, "tasks.systemd_failed", detail=(err or out).strip()[:300])
    result["success"] = True
    return result


def remove_units(task_id: str) -> None:
    service, timer = unit_names(task_id)
    _systemctl("disable", "--now", timer)
    _systemctl("stop", service, timeout=320)
    for name in (service, timer):
        try:
            os.unlink(os.path.join(UNIT_DIR, name))
        except OSError:
            pass
    _systemctl("daemon-reload")


def _unit_state(task_id: str) -> dict[str, Any]:
    service, timer = unit_names(task_id)
    _, active, _ = _systemctl("is-active", service, timeout=10)
    _, nxt, _ = _systemctl("show", timer, "-p", "NextElapseUSecRealtime", "--value", timeout=10)
    return {"running": active.strip() in ("active", "activating"), "next_run": nxt.strip() or None}


# --------------------------------------------------------------------------
# public API (CRUD + actions)
# --------------------------------------------------------------------------


def _endpoint_key(task_id: str) -> str:
    return f"task-{task_id}"


def _store_endpoint_password(task_id: str, rec: dict[str, Any], data: dict[str, Any]) -> dict[str, Any] | None:
    """Keep the SMB password of a one-off remote location in its own 0600
    credentials file (never in tasks.json, never returned to the UI)."""
    key = _endpoint_key(task_id)
    endpoint = (rec.get("remote") or {}).get("endpoint")
    if not endpoint or endpoint.get("protocol") != "smb" or not endpoint.get("smb_user"):
        remote_mounts.remove_endpoint_password(key)
        return None
    sent = (data.get("remote") or {}).get("endpoint") if isinstance(data.get("remote"), dict) else None
    sent = sent if isinstance(sent, dict) else {}
    password = sent.get("password")
    if not (isinstance(password, str) and password):
        password = "" if sent.get("clear_password") is True else (remote_mounts._read_creds_password(key) or "")
    try:
        remote_mounts.write_endpoint_password(key, endpoint, password)
    except OSError as exc:
        return errors.io_failed({"success": False}, exc, key)
    return None


def _public(task: dict[str, Any]) -> dict[str, Any]:
    out = dict(task)
    endpoint = (task.get("remote") or {}).get("endpoint")
    if endpoint:
        out["remote"] = {**task["remote"], "endpoint": {**endpoint, "password_set": remote_mounts.endpoint_password_set(_endpoint_key(task["id"]), endpoint)}}
    state = _unit_state(task["id"])
    runs = load_runs(task["id"])
    last = runs[-1] if runs else None
    if last and last.get("status") == "running" and not state["running"]:
        last = {**last, "status": "interrupted"}
    out["running"] = state["running"]
    out["next_run"] = state["next_run"] if task["enabled"] else None
    out["last_run"] = {k: v for k, v in last.items() if k != "output"} if last else None
    return out


def list_tasks() -> dict[str, Any]:
    return {"success": True, "tasks": [_public(t) for t in _load()]}


def history(task_id: str) -> dict[str, Any]:
    result: dict[str, Any] = {"success": False}
    task = get_task(task_id)
    if task is None:
        return errors.fail(result, "tasks.not_found")
    runs = list(reversed(load_runs(task_id)))
    if runs and runs[0].get("status") == "running" and not _unit_state(task_id)["running"]:
        runs[0] = {**runs[0], "status": "interrupted"}
    return {"success": True, "name": task["name"], "runs": runs}


def create(data: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {"success": False}
    with _lock:
        tasks = _load()
        if len(tasks) >= MAX_TASKS:
            return errors.fail(result, "tasks.too_many", max=MAX_TASKS)
        rec, err = _validate(data, None, tasks)
        if err:
            return err
        rec["id"] = secrets.token_hex(6)
        rec["created"] = state_store_now()
        failed = _store_endpoint_password(rec["id"], rec, data)
        if failed:
            return failed
        tasks.append(rec)
        saved = _save(tasks)
        if not saved["success"]:
            return errors.fail(result, "tasks.save_failed", detail=saved.get("error") or "")
        units = apply_units(rec)
        if not units["success"]:
            _save(tasks[:-1])
            remove_units(rec["id"])
            return units
    result["success"] = True
    result["id"] = rec["id"]
    return result


def update(task_id: str, data: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {"success": False}
    with _lock:
        tasks = _load()
        current = next((t for t in tasks if t["id"] == task_id), None)
        if current is None:
            return errors.fail(result, "tasks.not_found")
        rec, err = _validate({**data, "kind": current["kind"]}, current, [t for t in tasks if t["id"] != task_id])
        if err:
            return err
        rec["id"], rec["created"] = task_id, current.get("created")
        if "remote" in data:
            failed = _store_endpoint_password(task_id, rec, data)
            if failed:
                return failed
        new_tasks = [rec if t["id"] == task_id else t for t in tasks]
        saved = _save(new_tasks)
        if not saved["success"]:
            return errors.fail(result, "tasks.save_failed", detail=saved.get("error") or "")
        units = apply_units(rec)
        if not units["success"]:
            return units
    result["success"] = True
    return result


def rebase_paths(old: str, new: str) -> list[str]:
    """A folder was moved or renamed (a remote mount got another mount point): every local
    path of every task that lay inside it follows. Returns the names of the changed tasks.
    Paths inside free-text commands cannot be rewritten safely and are left alone."""
    def moved(path: Any) -> Any:
        if isinstance(path, str) and (path == old or path.startswith(old + "/")):
            return new + path[len(old):]
        return path

    changed: list[str] = []
    with _lock:
        tasks = _load()
        for task in tasks:
            before = json.dumps([task.get("source"), task.get("dest"), [i.get("local") for i in task.get("items", [])]])
            if task.get("kind") == "rsync":
                task["source"], task["dest"] = moved(task.get("source")), moved(task.get("dest"))
            elif task.get("kind") == "rsync_set":
                for item in task.get("items", []):
                    item["local"] = moved(item.get("local"))
            if json.dumps([task.get("source"), task.get("dest"), [i.get("local") for i in task.get("items", [])]]) != before:
                changed.append(task.get("name", ""))
        if changed and not _save(tasks)["success"]:
            return []
    return changed


def set_enabled(task_id: str, enabled: bool) -> dict[str, Any]:
    result: dict[str, Any] = {"success": False}
    if not isinstance(enabled, bool):
        return _bad(result, "enabled")
    task = get_task(task_id)
    if task is None:
        return errors.fail(result, "tasks.not_found")
    return update(task_id, {"enabled": enabled})


def delete(task_id: str) -> dict[str, Any]:
    result: dict[str, Any] = {"success": False}
    with _lock:
        tasks = _load()
        if not any(t["id"] == task_id for t in tasks):
            return errors.fail(result, "tasks.not_found")
        remove_units(task_id)
        remote_mounts.remove_endpoint_password(_endpoint_key(task_id))
        saved = _save([t for t in tasks if t["id"] != task_id])
        if not saved["success"]:
            return errors.fail(result, "tasks.save_failed", detail=saved.get("error") or "")
        try:
            os.unlink(os.path.join(state_store.STATE_DIR, run_file(task_id)))
        except OSError:
            pass
    result["success"] = True
    return result


def run_now(task_id: str) -> dict[str, Any]:
    result: dict[str, Any] = {"success": False}
    task = get_task(task_id)
    if task is None:
        return errors.fail(result, "tasks.not_found")
    if _unit_state(task_id)["running"]:
        return errors.fail(result, "tasks.already_running", name=task["name"])
    service, _ = unit_names(task_id)
    code, out, err = _systemctl("start", "--no-block", service)
    if code != 0:
        return errors.fail(result, "tasks.systemd_failed", detail=(err or out).strip()[:300])
    result["success"] = True
    return result


VERIFY_MODES = ("check", "repair")
REQUEST_TTL_SECONDS = 120


def request_path(task_id: str) -> str:
    return os.path.join(LIVE_DIR, f"nas-monitor-task-{task_id}.request")


def verify(task_id: str, mode: Any, item: Any = None) -> dict[str, Any]:
    """Start a checksum comparison of a finished copy, on demand: "check" only reports the
    differences, "repair" copies the differing files from the source over the destination.
    The request travels to the runner in a small 0600 file next to its lock."""
    result: dict[str, Any] = {"success": False}
    task = get_task(task_id)
    if task is None:
        return errors.fail(result, "tasks.not_found")
    if task["kind"] not in ("rsync", "rsync_set"):
        return errors.fail(result, "tasks.verify_unsupported")
    if mode not in VERIFY_MODES:
        return _bad(result, "mode")
    if item is not None and not (task["kind"] == "rsync_set" and any(i["id"] == item for i in task["items"])):
        return _bad(result, "item")
    if _unit_state(task_id)["running"]:
        return errors.fail(result, "tasks.already_running", name=task["name"])
    path = request_path(task_id)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump({"mode": mode, "item": item, "ts": time.time()}, fh)
    except OSError as exc:
        return errors.io_failed(result, exc, path)
    service, _ = unit_names(task_id)
    code, out, err = _systemctl("start", "--no-block", service)
    if code != 0:
        _remove_quietly(path)
        return errors.fail(result, "tasks.systemd_failed", detail=(err or out).strip()[:300])
    result["success"] = True
    return result


def _remove_quietly(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def take_request(task_id: str) -> dict[str, Any] | None:
    """What the runner was asked to do this time (consumed once); None for a scheduled start."""
    path = request_path(task_id)
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    finally:
        _remove_quietly(path)
    if (not isinstance(data, dict) or data.get("mode") not in VERIFY_MODES
            or not isinstance(data.get("ts"), (int, float)) or time.time() - data["ts"] > REQUEST_TTL_SECONDS):
        return None
    return {"mode": data["mode"], "item": data.get("item") if isinstance(data.get("item"), str) else None}


def stop(task_id: str) -> dict[str, Any]:
    result: dict[str, Any] = {"success": False}
    task = get_task(task_id)
    if task is None:
        return errors.fail(result, "tasks.not_found")
    if not _unit_state(task_id)["running"]:
        return errors.fail(result, "tasks.not_running", name=task["name"])
    service, _ = unit_names(task_id)
    code, out, err = _systemctl("stop", service, timeout=320)
    if code != 0:
        return errors.fail(result, "tasks.systemd_failed", detail=(err or out).strip()[:300])
    result["success"] = True
    return result


def wake_test(mac: Any) -> dict[str, Any]:
    """Send one magic packet (the dialog's "wake now" test button)."""
    result: dict[str, Any] = {"success": False}
    normalized = remote_power.normalize_mac(mac)
    if normalized is None:
        return _bad(result, "remote.mac")
    try:
        result["sent"] = remote_power.send_wol(normalized)
    except OSError as exc:
        return errors.fail(result, "tasks.wake_failed", detail=str(exc))
    result["success"] = True
    return result


def failed_tasks() -> list[dict[str, Any]]:
    """Enabled tasks whose latest run did not succeed - for the alert engine."""
    out = []
    for task in _load():
        # a finished one-off task is switched off but its failure still counts
        if not task.get("enabled", True) and task["schedule"]["type"] != "once":
            continue
        runs = load_runs(task["id"])
        if not runs:
            continue
        last = runs[-1]
        status = last.get("status")
        if status == "running" and not _unit_state(task["id"])["running"]:
            status = "interrupted"
        if status in ("failed", "timeout", "interrupted"):
            out.append({"id": task["id"], "name": task["name"], "status": status, "reason": last.get("reason", "")})
    return out


LIVE_DIR = "/run"
LIVE_CHUNK = 200_000


def live_path(task_id: str) -> str:
    return os.path.join(LIVE_DIR, f"nas-monitor-task-{task_id}.log")


def live_output(task_id: str, offset: Any = 0) -> dict[str, Any]:
    """What a run has printed so far, from byte `offset` on, for the live
    preview. `reset` tells the client the file was trimmed or replaced by a
    newer run, so it should drop what it had and start from the top."""
    result: dict[str, Any] = {"success": False}
    task = get_task(task_id)
    if task is None:
        return errors.fail(result, "tasks.not_found")
    try:
        offset = int(offset)
    except (TypeError, ValueError):
        offset = 0
    path = live_path(task_id)
    data, new_offset, reset = b"", 0, False
    try:
        size = os.path.getsize(path)
        if offset < 0 or offset > size:
            offset, reset = 0, True
        with open(path, "rb") as fh:
            fh.seek(offset)
            data = fh.read(LIVE_CHUNK)
        new_offset = offset + len(data)
    except OSError:
        pass
    _, active, _ = _systemctl("is-active", unit_names(task_id)[0], timeout=10)
    return {"success": True, "name": task["name"], "running": active.strip() in ("active", "activating"),
            "offset": new_offset, "reset": reset, "text": data.decode("utf-8", errors="replace")}


def state_store_now() -> str:
    import datetime

    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
