"""
nas_monitor.alerts
--------------------
Alerting: a small engine that watches the box and tells the admin when
something needs attention - on the dashboard (banner + Alerts tab) and,
when configured, by e-mail over SMTP and/or as a push notification
through ntfy (two independent channels).

How it runs
    A daemon thread inside the panel process ticks every minute, so
    alerts go out with no browser open. gunicorn runs several workers;
    exactly one of them (whoever holds the leader flock) actually ticks,
    the others just keep trying to take over if it dies. A second lock
    serialises a tick against the "check now" button.

What it watches (each group can be switched off)
    raid      degraded / inactive arrays, rebuild/resync/reshape start and
              end, mismatches found by a scrub
    smart     failing SMART status, pending/unreadable sectors,
              reallocated sectors, SSD wear, temperature, failed self-test
    space     volumes and share limits (quota) that are nearly full
    services  watched systemd units that are down
    docker    crashed / restarting / unhealthy containers
    system    reboot required, security updates waiting

Life of an alert
    A condition has to be seen on CONFIRM_SAMPLES consecutive ticks
    before it becomes an alert (a service restarting during an apt
    upgrade must not page anyone). New alert -> one message. Still
    active after `repeat_hours` -> one reminder. Gone -> one "resolved"
    message. Everything from one tick goes out as ONE digest per channel. An
    acknowledged alert stays visible but sends no reminders; it is
    un-acknowledged again if it gets worse.

    A check that cannot run (smartctl missing, Docker socket gone) is
    never read as "all clear": the alerts it owns are kept as they are.

    A message that cannot be delivered waits in an outbox and is retried
    every RETRY_SECONDS; nothing is lost while the SMTP or ntfy server is
    down. Each outbox entry tracks which channels still owe it, so a
    failing channel never blocks the other one or causes duplicates there.
"""

from __future__ import annotations

import copy
import fcntl
import http.client
import json
import os
import re
import smtplib
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any, Callable, Iterator

from nas_monitor import alert_texts, docker_manage, errors, monitor, quota, remote_mounts, scheduler, smb_shares, state_store, system_tools, system_update

CONFIG_FILE = "alerts_config.json"
STATE_FILE = "alerts_state.json"
STATE_LOCK = "alerts-state.lock"
TICK_LOCK = "alerts-tick.lock"
LEADER_LOCK = "alerts-leader.lock"

TICK_SECONDS = 60
INITIAL_DELAY_SECONDS = 20
CONFIRM_SAMPLES = 2
RETRY_SECONDS = 300
SLOW_RETRY_SECONDS = 1800
OUTBOX_LIMIT = 100
OUTBOX_MAX_AGE_SECONDS = 72 * 3600
HISTORY_LIMIT = 200
SMTP_TIMEOUT = 20
NTFY_TIMEOUT = 20
NTFY_DEFAULT_SERVER = "https://ntfy.sh"
CHANNELS = ("email", "ntfy")
CRITICAL_SPACE_PERCENT = 97
SPACE_HYSTERESIS = 2
TEMP_HYSTERESIS = 3
LANGUAGES = alert_texts.LANGUAGES
SECURITIES = ("starttls", "ssl", "none")

# kind -> the check that produces it.
KIND_CHECK = {
    "raid_degraded": "raid", "raid_inactive": "raid", "raid_rebuild": "raid",
    "raid_resync": "raid", "raid_reshape": "raid", "raid_mismatch": "raid",
    "smart_failed": "smart", "smart_pending": "smart", "smart_realloc": "smart",
    "smart_wear": "smart", "smart_temp": "smart", "smart_selftest": "smart",
    "space_full": "space", "quota_full": "quota",
    "service_down": "services",
    "container_crashed": "docker", "container_unhealthy": "docker",
    "reboot_required": "reboot", "security_updates": "updates",
}
# check -> the rule switch that enables it.
CHECK_RULE = {
    "raid": "raid", "smart": "smart", "space": "space", "quota": "space",
    "services": "services", "docker": "docker", "remote_mounts": "services", "tasks": "system", "reboot": "system", "updates": "system",
}
RULES = ("raid", "smart", "space", "services", "docker", "system")
SLOW_CHECKS = {"smart": 30 * 60, "quota": 10 * 60, "updates": 6 * 3600}
SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": True,
    "language": "pl",
    "rules": {rule: True for rule in RULES},
    "space_warn_percent": 90,
    "temp_warn_c": 55,
    "repeat_hours": 24,
    "services": ["smbd", "nmbd", "nginx", "fail2ban", "docker", "smartmontools"],
    "email": {
        "enabled": False,
        "host": "",
        "port": 587,
        "security": "starttls",
        "username": "",
        "password": "",
        "from": "",
        "to": [],
    },
    "ntfy": {
        "enabled": False,
        "server": NTFY_DEFAULT_SERVER,
        "topic": "",
        "token": "",
    },
}
_NUMERIC = {
    "space_warn_percent": (50, 99),
    "temp_warn_c": (30, 100),
    "repeat_hours": (1, 720),
}
MAX_RECIPIENTS = 5
MAX_SERVICES = 20
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-]{0,252}$")
_ADDR_RE = re.compile(r"^[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,190}$")
_SERVICE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._:\-]{0,63}$")
_PASSWORD_MAX = 512
_NTFY_SERVER_RE = re.compile(r"^https?://[A-Za-z0-9][A-Za-z0-9.\-]{0,252}(:\d{1,5})?(/[A-Za-z0-9._~\-/]{0,100})?$")
_NTFY_TOPIC_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_NTFY_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,256}$")

_RAID_PROGRESS_KINDS = {"recovery": "raid_rebuild", "resync": "raid_resync", "reshape": "raid_reshape"}
_SYS_BLOCK = "/sys/block"
_PROC_MOUNTS = "/proc/mounts"
_DATA_FS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs", "ntfs", "ntfs3", "exfat", "jfs", "reiserfs", "fuseblk"}
_SKIP_MOUNT_PREFIXES = ("/var/lib/docker", "/var/lib/containers", "/snap")
_BENIGN_EXIT_CODES = {0, 137, 143}  # clean exit, SIGKILL / SIGTERM from `docker stop`
_ENABLED_UNIT_STATES = {"enabled", "enabled-runtime"}


class _Unavailable(Exception):
    """A check could not run - its existing alerts must be left alone."""


class _Retry(Exception):
    """A slow check should simply be tried again on the next tick."""


# --------------------------------------------------------------------------
# Locks and time
# --------------------------------------------------------------------------


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


@contextmanager
def _flock(name: str, blocking: bool = True) -> Iterator[bool]:
    """Exclusive advisory lock on a file in the state dir. Yields whether
    the lock was obtained (always True when blocking)."""
    os.makedirs(state_store.STATE_DIR, mode=0o700, exist_ok=True)
    fd = os.open(os.path.join(state_store.STATE_DIR, name), os.O_RDWR | os.O_CREAT, 0o600)
    got = False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            got = True
        except BlockingIOError:
            got = False
        yield got
    finally:
        os.close(fd)  # also drops the lock


def _state_lock():
    return _flock(STATE_LOCK, True)


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------


def default_config() -> dict[str, Any]:
    return copy.deepcopy(DEFAULT_CONFIG)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _clean_list(values: Any, pattern: re.Pattern, limit: int) -> list[str] | None:
    if not isinstance(values, list) or len(values) > limit:
        return None
    out: list[str] = []
    for item in values:
        if not isinstance(item, str) or not pattern.match(item.strip()):
            return None
        if item.strip() not in out:
            out.append(item.strip())
    return out


def load_config() -> dict[str, Any]:
    """Stored config merged over the defaults. Lenient on purpose: a
    hand-edited or half-corrupt file degrades to defaults field by field
    instead of taking the alert engine down (saving validates strictly)."""
    cfg = default_config()
    stored = state_store.load(CONFIG_FILE, default=None)
    if not isinstance(stored, dict):
        return cfg
    if isinstance(stored.get("enabled"), bool):
        cfg["enabled"] = stored["enabled"]
    if stored.get("language") in LANGUAGES:
        cfg["language"] = stored["language"]
    for key, (low, high) in _NUMERIC.items():
        if _is_int(stored.get(key)) and low <= stored[key] <= high:
            cfg[key] = stored[key]
    if isinstance(stored.get("rules"), dict):
        for rule in RULES:
            if isinstance(stored["rules"].get(rule), bool):
                cfg["rules"][rule] = stored["rules"][rule]
    services = _clean_list(stored.get("services"), _SERVICE_RE, MAX_SERVICES)
    if services is not None:
        cfg["services"] = services
    email = stored.get("email")
    if isinstance(email, dict):
        target = cfg["email"]
        if isinstance(email.get("enabled"), bool):
            target["enabled"] = email["enabled"]
        for key in ("host", "username", "password", "from"):
            if isinstance(email.get(key), str):
                target[key] = email[key]
        if _is_int(email.get("port")) and 1 <= email["port"] <= 65535:
            target["port"] = email["port"]
        if email.get("security") in SECURITIES:
            target["security"] = email["security"]
        recipients = _clean_list(email.get("to"), _ADDR_RE, MAX_RECIPIENTS)
        if recipients is not None:
            target["to"] = recipients
    ntfy = stored.get("ntfy")
    if isinstance(ntfy, dict):
        target = cfg["ntfy"]
        if isinstance(ntfy.get("enabled"), bool):
            target["enabled"] = ntfy["enabled"]
        if isinstance(ntfy.get("server"), str) and _NTFY_SERVER_RE.match(ntfy["server"]):
            target["server"] = ntfy["server"]
        if isinstance(ntfy.get("topic"), str) and (not ntfy["topic"] or _NTFY_TOPIC_RE.match(ntfy["topic"])):
            target["topic"] = ntfy["topic"]
        if isinstance(ntfy.get("token"), str) and (not ntfy["token"] or _NTFY_TOKEN_RE.match(ntfy["token"])):
            target["token"] = ntfy["token"]
    return cfg


def public_config(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """The config as the UI may see it: the SMTP password and the ntfy token
    never leave the server, only whether one is stored."""
    out = copy.deepcopy(cfg if cfg is not None else load_config())
    email = out["email"]
    email["password_set"] = bool(email.get("password"))
    email.pop("password", None)
    ntfy = out["ntfy"]
    ntfy["token_set"] = bool(ntfy.get("token"))
    ntfy.pop("token", None)
    return out


def _bad(result: dict[str, Any], field: str) -> dict[str, Any]:
    return errors.fail(result, "alerts.invalid_value", field=field)


def email_missing_field(email: dict[str, Any]) -> str | None:
    """First thing missing for e-mail to be usable, or None when ready."""
    if not email.get("host"):
        return "host"
    if not email.get("from"):
        return "from"
    if not email.get("to"):
        return "to"
    if email.get("username") and not email.get("password"):
        return "password"
    return None


def ntfy_missing_field(ntfy: dict[str, Any]) -> str | None:
    """First thing missing for ntfy push to be usable, or None when ready."""
    if not ntfy.get("server"):
        return "server"
    if not ntfy.get("topic"):
        return "topic"
    return None


def save_config(update: dict[str, Any]) -> dict[str, Any]:
    """Validate and store a (partial) config. Fields not present keep their
    value. The SMTP password is only replaced when a non-empty one is sent
    (or removed with clear_password) - the UI never gets it back to resend."""
    result: dict[str, Any] = {"success": False}
    new = load_config()

    if "enabled" in update:
        if not isinstance(update["enabled"], bool):
            return _bad(result, "enabled")
        new["enabled"] = update["enabled"]
    if "language" in update:
        if update["language"] not in LANGUAGES:
            return _bad(result, "language")
        new["language"] = update["language"]
    for key, (low, high) in _NUMERIC.items():
        if key in update:
            if not _is_int(update[key]) or not low <= update[key] <= high:
                return errors.fail(result, "alerts.invalid_number", field=key, min=low, max=high)
            new[key] = update[key]
    if "rules" in update:
        rules = update["rules"]
        if not isinstance(rules, dict):
            return _bad(result, "rules")
        for rule, value in rules.items():
            if rule not in RULES or not isinstance(value, bool):
                return _bad(result, "rules")
            new["rules"][rule] = value
    if "services" in update:
        services = _clean_list(update["services"], _SERVICE_RE, MAX_SERVICES)
        if services is None:
            return _bad(result, "services")
        new["services"] = services

    if "email" in update:
        email_in = update["email"]
        if not isinstance(email_in, dict):
            return _bad(result, "email")
        email = new["email"]
        if "enabled" in email_in:
            if not isinstance(email_in["enabled"], bool):
                return _bad(result, "email.enabled")
            email["enabled"] = email_in["enabled"]
        if "host" in email_in:
            host = email_in["host"]
            if not isinstance(host, str) or (host.strip() and not _HOST_RE.match(host.strip())):
                return _bad(result, "email.host")
            email["host"] = host.strip()
        if "port" in email_in:
            port = email_in["port"]
            if isinstance(port, str) and port.strip().isdigit():
                port = int(port.strip())
            if not _is_int(port) or not 1 <= port <= 65535:
                return _bad(result, "email.port")
            email["port"] = port
        if "security" in email_in:
            if email_in["security"] not in SECURITIES:
                return _bad(result, "email.security")
            email["security"] = email_in["security"]
        if "username" in email_in:
            user = email_in["username"]
            if not isinstance(user, str) or len(user) > 256 or re.search(r"[\r\n\x00]", user):
                return _bad(result, "email.username")
            email["username"] = user.strip()
        if email_in.get("clear_password") is True:
            email["password"] = ""
        password = email_in.get("password")
        if password is not None and password != "":
            if not isinstance(password, str) or len(password) > _PASSWORD_MAX or re.search(r"[\r\n\x00]", password):
                return _bad(result, "email.password")
            email["password"] = password
        if "from" in email_in:
            sender = email_in["from"]
            if not isinstance(sender, str) or (sender.strip() and not _ADDR_RE.match(sender.strip())):
                return errors.fail(result, "alerts.invalid_address", address=str(sender)[:80])
            email["from"] = sender.strip()
        if "to" in email_in:
            raw = email_in["to"]
            if isinstance(raw, str):
                raw = [p for p in re.split(r"[,;\s]+", raw) if p]
            if not isinstance(raw, list):
                return _bad(result, "email.to")
            if len(raw) > MAX_RECIPIENTS:
                return errors.fail(result, "alerts.too_many_recipients", max=MAX_RECIPIENTS)
            recipients: list[str] = []
            for address in raw:
                if not isinstance(address, str) or not _ADDR_RE.match(address.strip()):
                    return errors.fail(result, "alerts.invalid_address", address=str(address)[:80])
                if address.strip() not in recipients:
                    recipients.append(address.strip())
            email["to"] = recipients
        if email["enabled"]:
            missing = email_missing_field(email)
            if missing:
                return errors.fail(result, "alerts.email_incomplete", field=missing)

    if "ntfy" in update:
        ntfy_in = update["ntfy"]
        if not isinstance(ntfy_in, dict):
            return _bad(result, "ntfy")
        ntfy = new["ntfy"]
        if "enabled" in ntfy_in:
            if not isinstance(ntfy_in["enabled"], bool):
                return _bad(result, "ntfy.enabled")
            ntfy["enabled"] = ntfy_in["enabled"]
        if "server" in ntfy_in:
            server = ntfy_in["server"]
            if not isinstance(server, str):
                return _bad(result, "ntfy.server")
            server = server.strip().rstrip("/") or NTFY_DEFAULT_SERVER
            if not _NTFY_SERVER_RE.match(server):
                return _bad(result, "ntfy.server")
            ntfy["server"] = server
        if "topic" in ntfy_in:
            topic = ntfy_in["topic"]
            if not isinstance(topic, str) or (topic.strip() and not _NTFY_TOPIC_RE.match(topic.strip())):
                return _bad(result, "ntfy.topic")
            ntfy["topic"] = topic.strip()
        if ntfy_in.get("clear_token") is True:
            ntfy["token"] = ""
        token = ntfy_in.get("token")
        if token is not None and token != "":
            if not isinstance(token, str) or not _NTFY_TOKEN_RE.match(token.strip()):
                return _bad(result, "ntfy.token")
            ntfy["token"] = token.strip()
        if ntfy["enabled"]:
            missing = ntfy_missing_field(ntfy)
            if missing:
                return errors.fail(result, "alerts.ntfy_incomplete", field=missing)

    saved = state_store.save(CONFIG_FILE, new)
    if not saved["success"]:
        return errors.fail(result, "system.io_failed", path=CONFIG_FILE, detail=saved.get("error") or "")
    result["success"] = True
    result["config"] = public_config(new)
    return result


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------

_STATE_TYPES = {
    "active": dict, "pending": dict, "history": list, "outbox": list,
    "slow": dict, "scrub": dict, "send": dict, "send_ntfy": dict, "next_id": int,
    "last_tick": (str, type(None)), "last_tick_epoch": (int, float, type(None)),
    "last_error": (str, type(None)),
}


def _default_state() -> dict[str, Any]:
    return {
        "active": {}, "pending": {}, "history": [], "outbox": [], "slow": {},
        "scrub": {}, "send": {}, "send_ntfy": {}, "next_id": 1,
        "last_tick": None, "last_tick_epoch": None, "last_error": None,
    }


def _load_state() -> dict[str, Any]:
    state = _default_state()
    stored = state_store.load(STATE_FILE, default=None)
    if isinstance(stored, dict):
        for key, types in _STATE_TYPES.items():
            if key in stored and isinstance(stored[key], types) and not (key == "next_id" and isinstance(stored[key], bool)):
                state[key] = stored[key]
    return state


def _save_state(state: dict[str, Any]) -> None:
    state_store.save(STATE_FILE, state)


def _mutate(fn: Callable[[dict[str, Any]], Any]) -> Any:
    with _state_lock():
        state = _load_state()
        out = fn(state)
        _save_state(state)
        return out


# --------------------------------------------------------------------------
# Conditions (what the checks produce)
# --------------------------------------------------------------------------


def _cond(kind: str, subject: str, severity: str, params: dict[str, Any] | None = None,
          confirm: int | None = None, level: int | float | None = None) -> dict[str, Any]:
    return {
        "key": f"{kind}:{subject}" if subject else kind,
        "kind": kind,
        "subject": subject,
        "severity": severity,
        "params": params or {},
        "confirm": confirm or CONFIRM_SAMPLES,
        "level": level,
    }


def _num(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _read_md(name: str, leaf: str) -> str | None:
    try:
        with open(os.path.join(_SYS_BLOCK, name, "md", leaf), "r") as fh:
            return fh.read().strip()
    except OSError:
        return None


def _check_raid(cfg: dict[str, Any], state: dict[str, Any], now: float) -> list[dict[str, Any]]:
    conds: list[dict[str, Any]] = []
    scrub = state.setdefault("scrub", {})
    seen: set[str] = set()
    for arr in monitor.get_raid_arrays():
        name = arr["name"]
        seen.add(name)
        if arr.get("is_degraded"):
            kind = "raid_degraded" if arr.get("active") else "raid_inactive"
            conds.append(_cond(kind, name, "critical", {"working": arr.get("working_devices"), "expected": arr.get("expected_devices")}))
        progress_kind = _RAID_PROGRESS_KINDS.get(arr.get("progress_action"))
        if progress_kind and (arr.get("progress_percent") is not None or arr.get("progress_waiting")):
            conds.append(_cond(progress_kind, name, "info", {"percent": arr.get("progress_percent")}, confirm=1))

        sync_action = _read_md(name, "sync_action")
        mismatch = _num(_read_md(name, "mismatch_cnt"))
        entry = scrub.setdefault(name, {"running": False, "last_finished": None, "last_mismatch": None})
        if entry.get("running") and sync_action == "idle":
            entry["last_finished"] = _iso(now)
            entry["last_mismatch"] = mismatch
        entry["running"] = sync_action in ("check", "repair")
        if arr.get("level") in ("raid4", "raid5", "raid6") and sync_action == "idle" and mismatch > 0:
            conds.append(_cond("raid_mismatch", name, "warning", {"count": mismatch}, level=mismatch))
    for gone in [n for n in scrub if n not in seen]:
        del scrub[gone]
    return conds


def _check_smart(cfg: dict[str, Any], state: dict[str, Any], now: float) -> list[dict[str, Any]]:
    conds: list[dict[str, Any]] = []
    active = state["active"]
    for disk in monitor.list_disks():
        name = disk["name"]
        smart = monitor.get_smart_health(disk["path"])
        if not smart.get("available"):
            continue
        attrs = smart.get("attributes") or {}
        base = {"model": disk.get("model", "")}
        if smart.get("passed") is False:
            conds.append(_cond("smart_failed", name, "critical", dict(base), confirm=1))
        bad = sum(_num(attrs.get(k)) for k in ("pending_sectors", "offline_uncorrectable", "media_errors"))
        if bad:
            conds.append(_cond("smart_pending", name, "critical", {**base, "count": bad}, confirm=1, level=bad))
        realloc = _num(attrs.get("reallocated_sectors"))
        if realloc:
            conds.append(_cond("smart_realloc", name, "warning", {**base, "count": realloc}, confirm=1, level=realloc))
        wear = _num(attrs.get("percentage_used"))
        if wear >= 90:
            conds.append(_cond("smart_wear", name, "warning", {**base, "percent": wear}, confirm=1))
        temp = smart.get("temperature_c")
        threshold = cfg["temp_warn_c"] - (TEMP_HYSTERESIS if f"smart_temp:{name}" in active else 0)
        if _is_int(temp) and temp >= threshold:
            conds.append(_cond("smart_temp", name, "warning", {**base, "temp": temp}, confirm=1))
        if smart.get("selftest_failed"):
            conds.append(_cond("smart_selftest", name, "critical", dict(base), confirm=1))
    return conds


def _unescape_mount(text: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), text)


def _parse_mounts() -> list[tuple[str, str, str]]:
    mounts = []
    try:
        with open(_PROC_MOUNTS, "r") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 3:
                    mounts.append((_unescape_mount(parts[0]), _unescape_mount(parts[1]), parts[2]))
    except OSError:
        raise _Unavailable()
    return mounts


def _check_space(cfg: dict[str, Any], state: dict[str, Any], now: float) -> list[dict[str, Any]]:
    conds: list[dict[str, Any]] = []
    warn = cfg["space_warn_percent"]
    active = state["active"]
    seen_sources: set[str] = set()
    for source, mount, fstype in sorted(_parse_mounts(), key=lambda m: len(m[1])):
        if not source.startswith("/dev/") or fstype not in _DATA_FS or mount.startswith(_SKIP_MOUNT_PREFIXES):
            continue
        if source in seen_sources:  # bind mounts / btrfs subvolumes of one filesystem
            continue
        try:
            vfs = os.statvfs(mount)
        except OSError:
            continue
        seen_sources.add(source)
        used = (vfs.f_blocks - vfs.f_bfree) * vfs.f_frsize
        avail = vfs.f_bavail * vfs.f_frsize
        if used + avail <= 0:
            continue
        percent = used / (used + avail) * 100
        key = f"space_full:{mount}"
        threshold = warn - (SPACE_HYSTERESIS if key in active else 0)
        if percent >= threshold:
            severity = "critical" if percent >= max(CRITICAL_SPACE_PERCENT, warn) else "warning"
            conds.append(_cond("space_full", mount, severity, {"percent": round(percent, 1), "free_bytes": avail}))
    return conds


def _check_quota(cfg: dict[str, Any], state: dict[str, Any], now: float) -> list[dict[str, Any]]:
    conds: list[dict[str, Any]] = []
    warn = cfg["space_warn_percent"]
    active = state["active"]
    cache: dict = {}
    for share in smb_shares.list_shares().get("shares", []):
        path = share.get("path") or ""
        if not path:
            continue
        info = quota.get_share_quota(path, cache)
        limit, used = info.get("limit_bytes"), info.get("used_bytes")
        if not limit or used is None:
            continue
        percent = used / limit * 100
        key = f"quota_full:{share['name']}"
        threshold = warn - (SPACE_HYSTERESIS if key in active else 0)
        if percent >= threshold:
            severity = "critical" if percent >= 100 else "warning"
            conds.append(_cond("quota_full", share["name"], severity,
                               {"percent": round(percent, 1), "used_bytes": used, "limit_bytes": limit}, confirm=1))
    return conds


def _check_services(cfg: dict[str, Any], state: dict[str, Any], now: float) -> list[dict[str, Any]]:
    units = cfg["services"]
    if not units:
        return []
    systemctl = system_tools.find_binary("systemctl")
    if systemctl is None:
        raise _Unavailable()
    code, out, _ = system_tools.run(
        [systemctl, "show", "-p", "Id", "-p", "LoadState", "-p", "ActiveState", "-p", "UnitFileState", *units], timeout=10
    )
    if code != 0:
        raise _Unavailable()
    conds: list[dict[str, Any]] = []
    for block in out.split("\n\n"):
        props = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if props.get("LoadState") != "loaded":
            continue
        unit = props.get("Id", "")
        name = unit[:-8] if unit.endswith(".service") else unit
        active_state = props.get("ActiveState")
        enabled = props.get("UnitFileState") in _ENABLED_UNIT_STATES
        if active_state == "failed" or (active_state == "inactive" and enabled):
            conds.append(_cond("service_down", name, "critical", {}))
    return conds


def _check_docker(cfg: dict[str, Any], state: dict[str, Any], now: float) -> list[dict[str, Any]]:
    data = docker_manage.list_containers()
    if not data.get("available"):
        raise _Unavailable()
    conds: list[dict[str, Any]] = []
    for c in data.get("containers", []):
        name, status_text, cstate = c.get("name") or c.get("id", "?"), c.get("status", ""), c.get("state")
        if cstate == "restarting":
            conds.append(_cond("container_crashed", name, "warning", {"status": status_text}))
        elif cstate == "exited":
            m = re.search(r"Exited \((\d+)\)", status_text)
            if m and int(m.group(1)) not in _BENIGN_EXIT_CODES:
                conds.append(_cond("container_crashed", name, "warning", {"status": status_text}))
        elif cstate == "running" and "(unhealthy)" in status_text:
            conds.append(_cond("container_unhealthy", name, "warning", {"status": status_text}))
    return conds


def _check_remote_mounts(cfg: dict[str, Any], state: dict[str, Any], now: float) -> list[dict[str, Any]]:
    return [
        _cond("remote_mount_down", m["name"], "warning", {"host": m["host"]})
        for m in remote_mounts.down_mounts()
    ]


def _check_tasks(cfg: dict[str, Any], state: dict[str, Any], now: float) -> list[dict[str, Any]]:
    return [_cond("task_failed", t["name"], "warning", {}, confirm=1) for t in scheduler.failed_tasks()]


def _check_reboot(cfg: dict[str, Any], state: dict[str, Any], now: float) -> list[dict[str, Any]]:
    return [_cond("reboot_required", "", "warning", {})] if system_update.reboot_required() else []


def _check_updates(cfg: dict[str, Any], state: dict[str, Any], now: float) -> list[dict[str, Any]]:
    result = system_update.check_for_updates()
    if result.get("running"):
        raise _Retry()
    if not result.get("available") or result.get("error_code"):
        raise _Unavailable()
    security = [p for p in result.get("packages", []) if p.get("security")]
    return [_cond("security_updates", "", "warning", {"count": len(security)}, confirm=1)] if security else []


_FAST_CHECKS: dict[str, Callable] = {
    "raid": _check_raid,
    "space": _check_space,
    "services": _check_services,
    "docker": _check_docker,
    "remote_mounts": _check_remote_mounts,
    "tasks": _check_tasks,
    "reboot": _check_reboot,
}
_SLOW_CHECK_FNS: dict[str, Callable] = {
    "smart": _check_smart,
    "quota": _check_quota,
    "updates": _check_updates,
}


def _updates_stale(entry: dict[str, Any]) -> bool:
    """A system update ran after the cached result: the list is outdated."""
    try:
        return os.path.getmtime(system_update.LOG_PATH) > entry.get("at", 0)
    except OSError:
        return False


def _gather(cfg: dict[str, Any], state: dict[str, Any], now: float, force: bool) -> tuple[list[dict[str, Any]], set[str], set[str]]:
    """Run every due check. Returns (conditions, checks that could not run,
    checks that are switched off)."""
    conds: list[dict[str, Any]] = []
    failed: set[str] = set()
    disabled: set[str] = set()
    slow = state.setdefault("slow", {})
    for check, fn in _FAST_CHECKS.items():
        if not cfg["rules"][CHECK_RULE[check]]:
            disabled.add(check)
            continue
        try:
            conds.extend(fn(cfg, state, now))
        except _Unavailable:
            failed.add(check)
        except Exception:
            failed.add(check)
    for check, interval in SLOW_CHECKS.items():
        if not cfg["rules"][CHECK_RULE[check]]:
            disabled.add(check)
            slow.pop(check, None)
            continue
        entry = slow.get(check)
        due = (
            entry is None
            or (force and check != "updates")  # "check now" must not run apt-get update
            or now - entry.get("at", 0) >= interval
            or (check == "updates" and _updates_stale(entry))
        )
        if due:
            try:
                slow[check] = {"at": now, "conditions": _SLOW_CHECK_FNS[check](cfg, state, now)}
            except _Retry:
                pass
            except Exception:
                # keep the previous answer, try again in a while
                previous = entry["conditions"] if entry else []
                slow[check] = {"at": now - interval + SLOW_RETRY_SECONDS, "conditions": previous}
                if entry is None:
                    failed.add(check)
        entry = slow.get(check)
        if entry is not None:
            conds.extend(dict(c, confirm=1) for c in entry["conditions"])
        elif check not in failed:
            failed.add(check)
    return conds, failed, disabled


# --------------------------------------------------------------------------
# Applying conditions to the alert state
# --------------------------------------------------------------------------


def _queue(cfg: dict[str, Any], state: dict[str, Any], event: str, alert: dict[str, Any], now: float) -> None:
    """Record an event in the history and, for every channel that is on (e-mail,
    ntfy push), in the outbox. A muted alert's "resolved" is not announced."""
    hist_id = state["next_id"]
    state["next_id"] = hist_id + 1
    muted_resolve = event == "resolved" and alert.get("acked")
    wants = [] if muted_resolve else [ch for ch in CHANNELS if _channel_ready(cfg, ch)]
    entry = {
        "id": hist_id, "ts": _iso(now), "event": event, "key": alert["key"], "kind": alert["kind"],
        "subject": alert["subject"], "severity": alert["severity"], "params": alert["params"],
        "emailed": False if "email" in wants else None,
        "pushed": False if "ntfy" in wants else None,
    }
    state["history"].append(entry)
    if len(state["history"]) > HISTORY_LIMIT:
        state["history"] = state["history"][-HISTORY_LIMIT:]
    if wants:
        state["outbox"].append({
            "id": hist_id, "event": event, "severity": alert["severity"], "kind": alert["kind"],
            "subject": alert["subject"], "params": alert["params"], "at": now,
            "pending": list(wants),
        })
        if len(state["outbox"]) > OUTBOX_LIMIT:
            state["outbox"] = state["outbox"][-OUTBOX_LIMIT:]


def _apply(cfg: dict[str, Any], state: dict[str, Any], conds: list[dict[str, Any]],
           failed: set[str], disabled: set[str], now: float) -> None:
    active, pending = state["active"], state["pending"]
    repeat_after = cfg["repeat_hours"] * 3600
    seen: set[str] = set()
    for cond in conds:
        key = cond["key"]
        seen.add(key)
        alert = active.get(key)
        if alert is None:
            pending[key] = pending.get(key, 0) + 1
            if pending[key] >= cond["confirm"]:
                pending.pop(key, None)
                alert = {
                    "key": key, "kind": cond["kind"], "subject": cond["subject"], "severity": cond["severity"],
                    "params": cond["params"], "level": cond["level"], "since": _iso(now),
                    "last_notified": now, "acked": False,
                }
                active[key] = alert
                _queue(cfg, state, "raised", alert, now)
            continue
        escalated = SEVERITY_ORDER[cond["severity"]] < SEVERITY_ORDER.get(alert["severity"], 9)
        worse = cond["level"] is not None and alert.get("level") is not None and cond["level"] > alert["level"]
        alert["params"] = cond["params"]
        alert["severity"] = cond["severity"]
        alert["level"] = cond["level"]
        if escalated or worse:
            alert["acked"] = False
            alert["last_notified"] = now
            _queue(cfg, state, "raised", alert, now)
        elif (alert["severity"] != "info" and not alert.get("acked")
              and now - alert.get("last_notified", now) >= repeat_after):
            alert["last_notified"] = now
            _queue(cfg, state, "reminder", alert, now)

    for key in [k for k in pending if k not in seen]:
        del pending[key]
    for key in list(active):
        if key in seen:
            continue
        check = KIND_CHECK.get(active[key]["kind"])
        if check in failed:
            continue  # the check could not run: keep what we know
        alert = active.pop(key)
        if check in disabled:
            continue  # switched off: drop quietly
        _queue(cfg, state, "resolved", alert, now)


def _channel_ready(cfg: dict[str, Any], channel: str) -> bool:
    if channel == "email":
        return cfg["email"]["enabled"] and email_missing_field(cfg["email"]) is None
    return cfg["ntfy"]["enabled"] and ntfy_missing_field(cfg["ntfy"]) is None


def _send_state(state: dict[str, Any], channel: str) -> dict[str, Any]:
    return state["send"] if channel == "email" else state["send_ntfy"]


def _plan_send(cfg: dict[str, Any], state: dict[str, Any], now: float) -> dict[str, list[dict[str, Any]]] | None:
    """Outbox entries to deliver now, per channel, or None when nothing should
    be sent. An entry stays in the outbox until every channel it is waiting
    for has delivered it; a channel switched off in the meantime stops
    counting."""
    enabled = {ch for ch in CHANNELS if cfg[ch]["enabled"]}
    kept: list[dict[str, Any]] = []
    for entry in state["outbox"]:
        if now - entry.get("at", now) >= OUTBOX_MAX_AGE_SECONDS:
            continue
        pending = [ch for ch in entry.get("pending", ["email"]) if ch in enabled]
        if pending:
            entry["pending"] = pending
            kept.append(entry)
    state["outbox"] = kept
    plan: dict[str, list[dict[str, Any]]] = {}
    for channel in CHANNELS:
        if not _channel_ready(cfg, channel):
            continue
        entries = [e for e in kept if channel in e["pending"]]
        if not entries:
            continue
        send = _send_state(state, channel)
        if send.get("last_error") and now - send.get("last_attempt", 0) < RETRY_SECONDS:
            continue
        plan[channel] = list(entries)
    return plan or None


def _record_send(state: dict[str, Any], entries: list[dict[str, Any]], result: dict[str, Any], now: float,
                 channel: str = "email") -> None:
    send = _send_state(state, channel)
    send["last_attempt"] = now
    if result.get("success"):
        ids = {e["id"] for e in entries}
        for e in state["outbox"]:
            if e["id"] in ids:
                e["pending"] = [ch for ch in e.get("pending", ["email"]) if ch != channel]
        state["outbox"] = [e for e in state["outbox"] if e.get("pending", ["email"])]
        flag = "emailed" if channel == "email" else "pushed"
        for h in state["history"]:
            if h["id"] in ids:
                h[flag] = True
        send["last_success"] = _iso(now)
        send["last_error"] = None
    else:
        send["last_error"] = {"code": result.get("error_code", "system.unknown"),
                              "context": result.get("error_context") or {}, "at": _iso(now)}


# --------------------------------------------------------------------------
# SMTP
# --------------------------------------------------------------------------


def _hostname() -> str:
    try:
        return socket.gethostname() or "nas"
    except OSError:
        return "nas"


def _smtp_send(email_cfg: dict[str, Any], subject: str, body: str) -> dict[str, Any]:
    """Send one plain-text message. TLS certificates are always verified."""
    result: dict[str, Any] = {"success": False}
    host, port, security = email_cfg["host"], email_cfg["port"], email_cfg["security"]
    msg = EmailMessage()
    msg["From"] = email_cfg["from"]
    msg["To"] = ", ".join(email_cfg["to"])
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=_hostname())
    msg["Auto-Submitted"] = "auto-generated"
    msg.set_content(body)
    try:
        if security == "ssl":
            client = smtplib.SMTP_SSL(host, port, timeout=SMTP_TIMEOUT, context=ssl.create_default_context())
        else:
            client = smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT)
        with client:
            client.ehlo()
            if security == "starttls":
                client.starttls(context=ssl.create_default_context())
                client.ehlo()
            if email_cfg.get("username"):
                client.login(email_cfg["username"], email_cfg.get("password", ""))
            client.send_message(msg)
    except smtplib.SMTPAuthenticationError as exc:
        return errors.fail(result, "alerts.smtp_auth_failed", detail=str(exc)[:300])
    except (ssl.SSLError, smtplib.SMTPNotSupportedError) as exc:
        return errors.fail(result, "alerts.smtp_tls_failed", detail=str(exc)[:300])
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as exc:
        return errors.fail(result, "alerts.smtp_rejected", detail=str(exc)[:300])
    except (OSError, smtplib.SMTPException) as exc:
        return errors.fail(result, "alerts.smtp_connect_failed", detail=str(exc)[:300])
    result["success"] = True
    return result


def _ntfy_send(ntfy_cfg: dict[str, Any], title: str, message: str, priority: int = 3,
               tags: list[str] | None = None) -> dict[str, Any]:
    """Publish one notification through ntfy's JSON API (UTF-8 safe, unlike
    headers). HTTPS certificates are always verified."""
    result: dict[str, Any] = {"success": False}
    payload = {
        "topic": ntfy_cfg["topic"],
        "title": title.replace("\r", " ").replace("\n", " ")[:250],
        "message": message[:3500],
        "priority": priority,
        "tags": tags or [],
    }
    request = urllib.request.Request(
        ntfy_cfg["server"].rstrip("/"), data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "nas-monitor"},
    )
    if ntfy_cfg.get("token"):
        request.add_header("Authorization", "Bearer " + ntfy_cfg["token"])
    try:
        with urllib.request.urlopen(request, timeout=NTFY_TIMEOUT, context=ssl.create_default_context()) as resp:
            resp.read(65536)
    except urllib.error.HTTPError as exc:
        code = "alerts.ntfy_auth_failed" if exc.code in (401, 403) else "alerts.ntfy_rejected"
        return errors.fail(result, code, detail=f"HTTP {exc.code}")
    except urllib.error.URLError as exc:
        reason = exc.reason
        code = "alerts.ntfy_tls_failed" if isinstance(reason, ssl.SSLError) else "alerts.ntfy_connect_failed"
        return errors.fail(result, code, detail=str(reason)[:300])
    except ssl.SSLError as exc:
        return errors.fail(result, "alerts.ntfy_tls_failed", detail=str(exc)[:300])
    except (OSError, http.client.HTTPException) as exc:
        return errors.fail(result, "alerts.ntfy_connect_failed", detail=str(exc)[:300])
    result["success"] = True
    return result


def _push_priority_and_tags(entries: list[dict[str, Any]]) -> tuple[int, list[str]]:
    """ntfy priority 1-5 and emoji tags from the worst thing being announced."""
    live = [e for e in entries if e.get("event") != "resolved"]
    if not live:
        return 3, ["white_check_mark"]
    if any(e.get("severity") == "critical" for e in live):
        return 5, ["rotating_light"]
    if any(e.get("severity") == "warning" for e in live):
        return 4, ["warning"]
    return 2, ["information_source"]


def send_test(channel: str = "email") -> dict[str, Any]:
    """Send a test notification with the SAVED settings."""
    result: dict[str, Any] = {"success": False}
    cfg = load_config()
    now = time.time()
    if channel == "ntfy":
        missing = ntfy_missing_field(cfg["ntfy"])
        if missing:
            return errors.fail(result, "alerts.ntfy_incomplete", field=missing)
        title, body = alert_texts.render_test(cfg["language"], _hostname(), now, channel="push")
        sent = _ntfy_send(cfg["ntfy"], title, body, 3, ["white_check_mark"])
        key = "send_ntfy"
    else:
        missing = email_missing_field(cfg["email"])
        if missing:
            return errors.fail(result, "alerts.email_incomplete", field=missing)
        subject, body = alert_texts.render_test(cfg["language"], _hostname(), now)
        sent = _smtp_send(cfg["email"], subject, body)
        key = "send"
    if sent["success"]:
        def ok(state: dict[str, Any]) -> None:
            state[key].update({"last_attempt": now, "last_success": _iso(now), "last_error": None})
        _mutate(ok)
        return {"success": True}
    return sent


def _deliver(cfg: dict[str, Any], entries: list[dict[str, Any]], now: float) -> dict[str, Any]:
    subject, body = alert_texts.render_digest(cfg["language"], _hostname(), entries, now)
    return _smtp_send(cfg["email"], subject, body)


def _deliver_push(cfg: dict[str, Any], entries: list[dict[str, Any]], now: float) -> dict[str, Any]:
    title, body = alert_texts.render_digest(cfg["language"], _hostname(), entries, now)
    priority, tags = _push_priority_and_tags(entries)
    return _ntfy_send(cfg["ntfy"], title, body, priority, tags)


# --------------------------------------------------------------------------
# One tick
# --------------------------------------------------------------------------


def run_tick(force: bool = False, blocking: bool = True, now: float | None = None) -> dict[str, Any]:
    """Evaluate everything once. With blocking=False (the background loop)
    a tick that is already running elsewhere is skipped."""
    with _flock(TICK_LOCK, blocking) as got:
        if not got:
            return {"ran": False}
        return _tick(force, time.time() if now is None else now)


def _tick(force: bool, now: float) -> dict[str, Any]:
    cfg = load_config()
    to_send = None
    try:
        with _state_lock():
            work = _load_state()
        conds: list[dict[str, Any]] = []
        failed: set[str] = set()
        disabled: set[str] = set()
        if cfg["enabled"]:
            conds, failed, disabled = _gather(cfg, work, now, force)  # slow: runs without the state lock
        with _state_lock():
            state = _load_state()
            state["slow"], state["scrub"] = work["slow"], work["scrub"]
            if cfg["enabled"]:
                _apply(cfg, state, conds, failed, disabled, now)
            else:
                state["active"], state["pending"] = {}, {}
            state["last_tick"], state["last_tick_epoch"], state["last_error"] = _iso(now), now, None
            to_send = _plan_send(cfg, state, now) if cfg["enabled"] else None
            _save_state(state)
    except Exception as exc:  # the loop must survive anything
        message = f"{type(exc).__name__}: {exc}"[:300]
        try:
            _mutate(lambda s: s.update(last_error=message))
        except Exception:
            pass
        return {"ran": True, "error": str(exc)}

    for channel, entries in (to_send or {}).items():
        result = _deliver(cfg, entries, now) if channel == "email" else _deliver_push(cfg, entries, now)
        _mutate(lambda s, ch=channel, en=entries, res=result: _record_send(s, en, res, now, ch))
    return {"ran": True, "sent": bool(to_send)}


# --------------------------------------------------------------------------
# Background thread
# --------------------------------------------------------------------------

_thread: threading.Thread | None = None
_thread_pid: int | None = None
_leader_fd: int | None = None


def _try_leader() -> bool:
    global _leader_fd
    if _leader_fd is not None:
        return True
    os.makedirs(state_store.STATE_DIR, mode=0o700, exist_ok=True)
    fd = os.open(os.path.join(state_store.STATE_DIR, LEADER_LOCK), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return False
    _leader_fd = fd  # held for the life of the process
    return True


def _loop() -> None:
    time.sleep(INITIAL_DELAY_SECONDS)
    while True:
        try:
            if _try_leader():
                run_tick(blocking=False)
        except Exception:
            pass
        time.sleep(TICK_SECONDS)


def start_background() -> bool:
    """Start the tick thread in this process (once per process). Disabled
    by NAS_MONITOR_NO_BACKGROUND, which the test suite sets."""
    global _thread, _thread_pid
    if os.environ.get("NAS_MONITOR_NO_BACKGROUND"):
        return False
    if _thread is not None and _thread_pid == os.getpid() and _thread.is_alive():
        return True
    _thread = threading.Thread(target=_loop, name="nas-monitor-alerts", daemon=True)
    _thread_pid = os.getpid()
    _thread.start()
    return True


# --------------------------------------------------------------------------
# What the API serves
# --------------------------------------------------------------------------


def get_overview(history_limit: int = 100) -> dict[str, Any]:
    cfg = load_config()
    state = _load_state()
    alerts = sorted(state["active"].values(), key=lambda a: (SEVERITY_ORDER.get(a["severity"], 9), a.get("since", "")))
    counts = {"critical": 0, "warning": 0, "info": 0, "unacked": 0}
    for a in alerts:
        counts[a["severity"]] = counts.get(a["severity"], 0) + 1
        if not a.get("acked") and a["severity"] != "info":
            counts["unacked"] += 1
    send = state["send"]
    send_ntfy = state["send_ntfy"]
    last_epoch = state.get("last_tick_epoch")
    stale = bool(cfg["enabled"] and last_epoch is not None and time.time() - last_epoch > 5 * TICK_SECONDS)
    return {
        "enabled": cfg["enabled"],
        "email_enabled": _channel_ready(cfg, "email"),
        "ntfy_enabled": _channel_ready(cfg, "ntfy"),
        "active": alerts,
        "counts": counts,
        "history": list(reversed(state["history"]))[:history_limit],
        "last_check": state.get("last_tick"),
        "engine_stale": stale,
        "engine_error": state.get("last_error"),
        "outbox": len(state["outbox"]),
        "send": {"last_success": send.get("last_success"), "last_error": send.get("last_error")},
        "send_ntfy": {"last_success": send_ntfy.get("last_success"), "last_error": send_ntfy.get("last_error")},
    }


def set_ack(key: str, ack: bool) -> dict[str, Any]:
    result: dict[str, Any] = {"success": False}

    def change(state: dict[str, Any]) -> bool:
        alert = state["active"].get(key)
        if alert is None:
            return False
        alert["acked"] = bool(ack)
        return True

    if not isinstance(key, str) or not _mutate(change):
        return errors.fail(result, "alerts.not_found")
    result["success"] = True
    return result


def clear_history() -> dict[str, Any]:
    _mutate(lambda s: s.update(history=[]))
    return {"success": True}


def scrub_info() -> dict[str, Any]:
    """Last scrub bookkeeping per array (read by the health schedule view)."""
    return _load_state().get("scrub", {})
