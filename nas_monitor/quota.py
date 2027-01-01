"""
nas_monitor.quota
-------------------
Per-share disk limits, built on filesystem *project quotas*: a limit on a
directory tree, independent of which user writes into it. (Per-user and
per-group limits use the same machinery - usrquota/grpquota - and are the
planned next step; arrays are created with those enabled up front so that
later needs no reformat.)

What a limit means depends on the filesystem the share lives on, so every
call starts by working that out:

  ext4   supported. The quota *feature* must be on the filesystem
         (mkfs.ext4 -O quota,project -Q ..., done by this tool for new
         filesystems; tune2fs on an unmounted one otherwise).
  xfs    supported. Needs the usrquota/prjquota mount options.
  btrfs  not supported here: limits are per *subvolume* (qgroups), and a
         share is a plain directory.
  other  (exfat, ...) no quota support.

State is reported as one of
  ready         limits can be set
  needs_enable  the filesystem could do it but quotas are not switched on
  unsupported   with a `reason` code; nothing to enable

Nothing here produces prose - codes only (see errors.py).

How a limit is stored: the directory gets a project id (`chattr -p ID +P`,
inherited by everything created inside) and the id gets a block limit
(`setquota -P`). The id is read back from the directory itself
(`lsattr -p`), so the filesystem stays the single source of truth; the
only thing kept in the panel's state is the highest id handed out, so ids
are never reused after a limit is removed.
"""

from __future__ import annotations

import os
import re
from typing import Any

from nas_monitor import errors, state_store, system_tools

STATE_FILE = "quota_projects.json"
FIRST_PROJECT_ID = 1000
MIN_LIMIT_BYTES = 1024 * 1024  # 1 MiB - below that a limit is a typo
SUPPORTED_FILESYSTEMS = {"ext4", "xfs"}
CHATTR_TIMEOUT = 900  # recursive over an existing tree
TOOL_TIMEOUT = 30

# repquota data row: "#1001   --   1024   2097152   2097152   ..." (1 KiB blocks)
_REPQUOTA_ROW = re.compile(r"^#?(\d+)\s+\S+\s+(\d+)\s+(\d+)\s+(\d+)")
_LSATTR_ID = re.compile(r"^\s*(\d+)\s")
_QUOTAON_ON = re.compile(r"\bis on\b")


def mount_info(path: str) -> dict[str, str] | None:
    """Mount point, filesystem type and backing device of whatever holds
    `path`, or None when it can't be determined."""
    findmnt = system_tools.find_binary("findmnt")
    if findmnt is None:
        return None
    code, out, _ = system_tools.run([findmnt, "-n", "-T", path, "-o", "TARGET,FSTYPE,SOURCE"], timeout=TOOL_TIMEOUT)
    if code != 0:
        return None
    parts = out.strip().split(None, 2)
    if len(parts) < 3:
        return None
    return {"mount_point": parts[0], "fstype": parts[1], "device": parts[2]}


def filesystem_state(path: str, _cache: dict | None = None) -> dict[str, Any]:
    """{state, reason?, fstype, mount_point, device} for the filesystem
    holding `path`. `_cache` (a dict the caller keeps for one request)
    avoids re-asking about the same mount point for every share."""
    info = mount_info(path)
    if info is None:
        return {"state": "unsupported", "reason": "mount_unknown"}
    key = ("state", info["mount_point"])
    if _cache is not None and key in _cache:
        return _cache[key]

    result: dict[str, Any] = {"state": "unsupported", **info}
    fstype = info["fstype"]
    if fstype == "btrfs":
        result["reason"] = "btrfs_subvolume"
    elif fstype not in SUPPORTED_FILESYSTEMS:
        result["reason"] = "filesystem"
    else:
        quotaon = system_tools.find_binary("quotaon")
        if quotaon is None:
            result["reason"] = "tools_missing"
        else:
            code, out, err = system_tools.run([quotaon, "-p", "-P", info["mount_point"]], timeout=TOOL_TIMEOUT)
            result["state"] = "ready" if _QUOTAON_ON.search(out + err) else "needs_enable"
    if _cache is not None:
        _cache[key] = result
    return result


def _project_id(path: str) -> int:
    lsattr = system_tools.find_binary("lsattr")
    if lsattr is None:
        return 0
    code, out, _ = system_tools.run([lsattr, "-d", "-p", path], timeout=TOOL_TIMEOUT)
    if code != 0:
        return 0
    m = _LSATTR_ID.match(out)
    return int(m.group(1)) if m else 0


def _report(mount_point: str, _cache: dict | None = None) -> dict[int, dict[str, int]]:
    """project id -> {used, soft, hard} in bytes, from repquota."""
    key = ("report", mount_point)
    if _cache is not None and key in _cache:
        return _cache[key]
    rows: dict[int, dict[str, int]] = {}
    repquota = system_tools.find_binary("repquota")
    if repquota is not None:
        code, out, _ = system_tools.run([repquota, "-P", "-n", mount_point], timeout=TOOL_TIMEOUT)
        if code == 0:
            for line in out.splitlines():
                m = _REPQUOTA_ROW.match(line.strip())
                if m:
                    pid, used, soft, hard = (int(x) for x in m.groups())
                    rows[pid] = {"used": used * 1024, "soft": soft * 1024, "hard": hard * 1024}
    if _cache is not None:
        _cache[key] = rows
    return rows


def get_share_quota(path: str, _cache: dict | None = None) -> dict[str, Any]:
    """Everything the UI needs for one share: filesystem state plus the
    current limit/usage when there is one."""
    info = filesystem_state(path, _cache)
    out: dict[str, Any] = dict(info)
    out["limit_bytes"] = None
    out["used_bytes"] = None
    if info["state"] != "ready" or not os.path.isdir(path):
        return out
    pid = _project_id(path)
    if pid:
        row = _report(info["mount_point"], _cache).get(pid)
        if row and row["hard"] > 0:
            out["limit_bytes"] = row["hard"]
            out["used_bytes"] = row["used"]
    return out


def _next_project_id(mount_point: str) -> int:
    known = _report(mount_point)
    stored = state_store.load(STATE_FILE, {}) or {}
    last = stored.get("last_id", FIRST_PROJECT_ID - 1) if isinstance(stored, dict) else FIRST_PROJECT_ID - 1
    new_id = max([last, FIRST_PROJECT_ID - 1, *known.keys()]) + 1
    state_store.save(STATE_FILE, {"last_id": new_id})
    return new_id


def set_share_quota(path: str, limit_bytes: Any) -> dict[str, Any]:
    """Create or change the limit of a share directory. limit_bytes None
    (or 0) removes it."""
    result: dict[str, Any] = {"success": False}
    if limit_bytes in (None, 0):
        return clear_share_quota(path)
    if isinstance(limit_bytes, bool) or not isinstance(limit_bytes, int):
        return errors.fail(result, "quota.invalid_limit")
    if limit_bytes < MIN_LIMIT_BYTES:
        return errors.fail(result, "quota.limit_too_small")
    if not os.path.isdir(path):
        return errors.fail(result, "quota.path_missing", path=path)

    info = filesystem_state(path)
    if info["state"] == "unsupported":
        return errors.fail(result, "quota.unsupported", reason=info.get("reason", ""), fstype=info.get("fstype", ""))
    if info["state"] == "needs_enable":
        return errors.fail(result, "quota.not_enabled", mount_point=info["mount_point"])

    chattr = system_tools.find_binary("chattr")
    setquota = system_tools.find_binary("setquota")
    if chattr is None:
        return errors.tool_missing(result, "chattr")
    if setquota is None:
        return errors.tool_missing(result, "setquota")

    pid = _project_id(path)
    if not pid:
        pid = _next_project_id(info["mount_point"])
        code, out, err = system_tools.run([chattr, "-R", "-p", str(pid), "+P", path], timeout=CHATTR_TIMEOUT)
        if code != 0:
            return errors.command_failed(result, err, out, code, "chattr")

    hard_kib = (limit_bytes + 1023) // 1024
    code, out, err = system_tools.run(
        [setquota, "-P", str(pid), "0", str(hard_kib), "0", "0", info["mount_point"]], timeout=TOOL_TIMEOUT
    )
    if code != 0:
        return errors.command_failed(result, err, out, code, "setquota")

    result["success"] = True
    result["project_id"] = pid
    result["limit_bytes"] = hard_kib * 1024
    return result


def clear_share_quota(path: str) -> dict[str, Any]:
    """Remove the limit. The project id stays on the directory (harmless:
    it only keeps usage accounting, with no limit attached), so setting a
    limit again later is instant instead of re-walking the whole tree."""
    result: dict[str, Any] = {"success": False}
    info = filesystem_state(path)
    if info["state"] != "ready":
        # nothing could have been set - removing a limit that can't exist is a no-op
        result["success"] = True
        result["limit_bytes"] = None
        return result
    pid = _project_id(path)
    if pid:
        setquota = system_tools.find_binary("setquota")
        if setquota is None:
            return errors.tool_missing(result, "setquota")
        code, out, err = system_tools.run(
            [setquota, "-P", str(pid), "0", "0", "0", "0", info["mount_point"]], timeout=TOOL_TIMEOUT
        )
        if code != 0:
            return errors.command_failed(result, err, out, code, "setquota")
    result["success"] = True
    result["limit_bytes"] = None
    return result
