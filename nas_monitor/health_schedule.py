"""
nas_monitor.health_schedule
------------------------------
The two routine health jobs a NAS should not skip, made visible and
switchable from the panel:

  scrub   a full read-and-compare pass over a RAID array (md "check"),
          which finds bad sectors and parity mismatches while the data
          is still recoverable. Debian 13 ships it as the systemd timers
          mdcheck_start/mdcheck_continue (first Sunday of the month, in
          6 h slices); older releases used /etc/cron.d/mdadm gated by
          AUTOCHECK in /etc/default/mdadm. The panel reports which of
          them is active, can switch it on, and can start/stop a scrub
          by hand.

  smartd  the SMART daemon; the distribution's default config only
          watches, it never runs self-tests. The panel can replace
          /etc/smartd.conf with one DEVICESCAN line that adds a short
          self-test daily and a long one on the 15th (away from the
          first-Sunday scrub). The original file is kept once as
          /etc/smartd.conf.nas-monitor.bak and can be put back; if smartd
          will not start with the new file the original is restored
          automatically.
"""

from __future__ import annotations

import os
import re
import shutil
from typing import Any

from nas_monitor import errors, system_tools

MD_SYS = "/sys/block"
AUTOCHECK_CONF = "/etc/default/mdadm"
CRON_MDADM = "/etc/cron.d/mdadm"
SCRUB_TIMERS = ("mdcheck_start.timer", "mdcheck_continue.timer")
SMARTD_CONF = "/etc/smartd.conf"
SMARTD_BACKUP = "/etc/smartd.conf.nas-monitor.bak"
SMARTD_MARKER = "# nas-monitor:managed"
SMARTD_SCHEDULE = "(S/../.././02|L/../15/./03)"
SMARTD_RUNNER = "/usr/share/smartmontools/smartd-runner"
SMARTD_SERVICES = ("smartmontools", "smartd")
_ARRAY_RE = re.compile(r"^md\d+$")
_REDUNDANT_LEVELS = {"raid1", "raid4", "raid5", "raid6", "raid10"}
_AUTOCHECK_RE = re.compile(r"^\s*AUTOCHECK\s*=\s*[\"']?([A-Za-z0-9]+)[\"']?", re.M)
_TRUE_WORDS = {"yes", "y", "1", "true", "t"}


def _read(path: str) -> str | None:
    try:
        with open(path, "r") as fh:
            return fh.read().strip()
    except OSError:
        return None


def _systemctl(*args: str, timeout: int = 20) -> tuple[int, str, str]:
    path = system_tools.find_binary("systemctl")
    if path is None:
        return 127, "", "systemctl not found"
    return system_tools.run([path, *args], timeout=timeout)


def _unit_props(unit: str, *props: str) -> dict[str, str]:
    code, out, _ = _systemctl("show", *[arg for p in props for arg in ("-p", p)], unit)
    if code != 0:
        return {}
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


# --------------------------------------------------------------------------
# Scrub
# --------------------------------------------------------------------------


def _autocheck_enabled() -> bool | None:
    text = _read(AUTOCHECK_CONF)
    if text is None:
        return None
    match = _AUTOCHECK_RE.search(text)
    return bool(match and match.group(1).lower() in _TRUE_WORDS)


def _array_rows(last: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    try:
        names = sorted((n for n in os.listdir(MD_SYS) if _ARRAY_RE.match(n)), key=lambda n: int(n[2:]))
    except OSError:
        return rows
    for name in names:
        base = os.path.join(MD_SYS, name, "md")
        level = _read(os.path.join(base, "level"))
        if level is None:
            continue
        percent = None
        completed = _read(os.path.join(base, "sync_completed")) or ""
        m = re.match(r"^(\d+)\s*/\s*(\d+)$", completed)
        if m and int(m.group(2)) > 0:
            percent = round(int(m.group(1)) / int(m.group(2)) * 100, 1)
        try:
            mismatch = int(_read(os.path.join(base, "mismatch_cnt")) or 0)
        except ValueError:
            mismatch = None
        seen = last.get(name) or {}
        rows.append({
            "name": name,
            "level": level,
            "supported": level in _REDUNDANT_LEVELS,
            "action": _read(os.path.join(base, "sync_action")) or "",
            "percent": percent,
            "mismatch_cnt": mismatch,
            "last_finished": seen.get("last_finished"),
            "last_mismatch": seen.get("last_mismatch"),
        })
    return rows


def scrub_status(last: dict[str, Any] | None = None) -> dict[str, Any]:
    """Which scheduler is active and the state of every array. `last` is
    the per-array bookkeeping the alert engine keeps (last finish time)."""
    timer = _unit_props(SCRUB_TIMERS[0], "LoadState", "ActiveState", "UnitFileState", "NextElapseUSecRealtime")
    timer_loaded = timer.get("LoadState") == "loaded"
    timer_on = timer_loaded and timer.get("UnitFileState") in ("enabled", "enabled-runtime") and timer.get("ActiveState") == "active"
    cron_present = os.path.isfile(CRON_MDADM)
    autocheck = _autocheck_enabled()
    cron_on = cron_present and bool(autocheck)
    if timer_on:
        method = "systemd"
    elif cron_on:
        method = "cron"
    else:
        method = "none"
    return {
        "method": method,
        "can_enable": timer_loaded or cron_present,
        "next_run": (timer.get("NextElapseUSecRealtime") or "") if timer_on else "",
        "arrays": _array_rows(last or {}),
    }


def enable_scrub_schedule() -> dict[str, Any]:
    """Switch the distribution's monthly scrub on."""
    result: dict[str, Any] = {"success": False}
    if _unit_props(SCRUB_TIMERS[0], "LoadState").get("LoadState") == "loaded":
        code, out, err = _systemctl("enable", "--now", *SCRUB_TIMERS, timeout=30)
        if code != 0:
            return errors.command_failed(result, err, out, code, "systemctl")
        result["success"] = True
        return result
    if os.path.isfile(CRON_MDADM):
        text = _read(AUTOCHECK_CONF) or ""
        if _AUTOCHECK_RE.search(text):
            new = _AUTOCHECK_RE.sub("AUTOCHECK=true", text, count=1)
        else:
            new = (text + "\n" if text else "") + "AUTOCHECK=true"
        try:
            with open(AUTOCHECK_CONF, "w") as fh:
                fh.write(new + "\n")
        except OSError as exc:
            return errors.io_failed(result, exc, AUTOCHECK_CONF)
        result["success"] = True
        return result
    return errors.fail(result, "health.scrub_schedule_unavailable")


def scrub_control(name: str, action: str) -> dict[str, Any]:
    """Start ("check") or stop a scrub on one array."""
    result: dict[str, Any] = {"success": False}
    if action not in ("start", "stop"):
        return errors.fail(result, "health.invalid_action")
    base = os.path.join(MD_SYS, name or "", "md")
    if not _ARRAY_RE.match(name or "") or not os.path.isdir(base):
        return errors.fail(result, "health.array_not_found", array=name or "")
    level = _read(os.path.join(base, "level")) or ""
    if level not in _REDUNDANT_LEVELS:
        return errors.fail(result, "health.scrub_unsupported", array=name, level=level)
    path = os.path.join(base, "sync_action")
    current = _read(path) or ""
    if action == "start":
        if current != "idle":
            return errors.fail(result, "health.scrub_busy", array=name, action=current)
        value = "check"
    else:
        if current not in ("check", "repair"):
            return errors.fail(result, "health.scrub_not_running", array=name)
        value = "idle"
    try:
        with open(path, "w") as fh:
            fh.write(value)
    except OSError as exc:
        return errors.io_failed(result, exc, path)
    result["success"] = True
    return result


# --------------------------------------------------------------------------
# smartd
# --------------------------------------------------------------------------


def _smartd_service() -> str | None:
    for name in SMARTD_SERVICES:
        if _unit_props(name, "LoadState").get("LoadState") == "loaded":
            return name
    return None


def _smartd_active(service: str | None) -> bool:
    if service is None:
        return False
    code, out, _ = _systemctl("is-active", service)
    return code == 0 and out.strip() == "active"


def smartd_status() -> dict[str, Any]:
    service = _smartd_service()
    text = _read(SMARTD_CONF)
    return {
        "installed": system_tools.find_binary("smartd") is not None,
        "service": service,
        "active": _smartd_active(service),
        "managed": bool(text and SMARTD_MARKER in text),
        "backup_exists": os.path.isfile(SMARTD_BACKUP),
    }


def smartd_content() -> str:
    tail = f" -m root -M exec {SMARTD_RUNNER}" if os.path.isfile(SMARTD_RUNNER) else ""
    return (
        f"{SMARTD_MARKER} - generated by nas-monitor (Alerts tab). Original: {SMARTD_BACKUP}\n"
        "# Short self-test daily 02:00-03:00, long self-test on the 15th 03:00-04:00.\n"
        f"DEVICESCAN -d removable -a -n standby -s {SMARTD_SCHEDULE}{tail}\n"
    )


def _write_conf(text: str | None) -> None:
    """Replace /etc/smartd.conf atomically; None removes it."""
    if text is None:
        try:
            os.remove(SMARTD_CONF)
        except FileNotFoundError:
            pass
        return
    tmp = SMARTD_CONF + ".nas-monitor.tmp"
    with open(tmp, "w") as fh:
        fh.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, SMARTD_CONF)


def _restart_smartd(service: str) -> tuple[bool, str]:
    code, out, err = _systemctl("restart", service, timeout=30)
    if code != 0:
        return False, (err or out).strip()[:300]
    if not _smartd_active(service):
        return False, "smartd is not active after restart"
    return True, ""


def smartd_apply() -> dict[str, Any]:
    """Install the managed config (daily short + monthly long self-test)."""
    result: dict[str, Any] = {"success": False}
    if system_tools.find_binary("smartd") is None:
        return errors.tool_missing(result, "smartd")
    service = _smartd_service()
    if service is None:
        return errors.fail(result, "health.smartd_service_missing")
    original = _read_raw(SMARTD_CONF)
    managed_already = bool(original and SMARTD_MARKER in original)
    try:
        if original is not None and not managed_already and not os.path.isfile(SMARTD_BACKUP):
            shutil.copy2(SMARTD_CONF, SMARTD_BACKUP)
        _write_conf(smartd_content())
    except OSError as exc:
        return errors.io_failed(result, exc, SMARTD_CONF)
    ok, detail = _restart_smartd(service)
    if not ok:
        try:
            _write_conf(original)
        except OSError:
            pass
        _restart_smartd(service)
        return errors.fail(result, "health.smartd_failed_restored", detail=detail)
    result["success"] = True
    return result


def _read_raw(path: str) -> str | None:
    try:
        with open(path, "r") as fh:
            return fh.read()
    except OSError:
        return None


def smartd_restore() -> dict[str, Any]:
    """Put the original /etc/smartd.conf back."""
    result: dict[str, Any] = {"success": False}
    backup = _read_raw(SMARTD_BACKUP)
    if backup is None:
        return errors.fail(result, "health.smartd_no_backup")
    service = _smartd_service()
    try:
        _write_conf(backup)
    except OSError as exc:
        return errors.io_failed(result, exc, SMARTD_CONF)
    if service is not None:
        ok, detail = _restart_smartd(service)
        if not ok:
            return errors.fail(result, "health.smartd_restart_failed", detail=detail)
    result["success"] = True
    return result
