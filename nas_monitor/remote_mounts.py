"""
nas_monitor.remote_mounts
---------------------------
Mounting other machines' storage on this NAS: SMB/CIFS shares, NFS
exports and SSHFS directories. Typical use: a backup target that is
another NAS, or a source for a scheduled rsync.

Model (full CRUD): every mount is a record in remote_mounts.json with an
id, a name, the protocol, the remote side, a local mount point, and two
switches - "read only" and "mount at boot". The records are the source of
truth; /etc/fstab is regenerated from them inside one clearly marked
block, so nothing else in fstab is ever touched.

Reliability rules (this NAS must boot and work while a remote machine is
off - that is the whole point of the design):
  * every entry carries nofail,_netdev and a short x-systemd.mount-timeout,
    so a missing host delays nothing for more than a moment;
  * a mount that is not "mount at boot" is written as noauto;
  * a mount that is down is reported as an alert (alerts.py), not hidden.

Secrets: an SMB password lives only in a root-only credentials file
(0600, in a 0700 directory below /etc/nas-monitor) that fstab points at
with credentials=; it is never returned to the UI, written to the
operations log or placed on a command line. SSHFS uses a key pair that
already exists on this NAS (the SSH certificates tab); no passwords.
"""

from __future__ import annotations

import os
import re
import secrets
import threading
from contextlib import contextmanager
from typing import Any, Iterator

from nas_monitor import errors, state_store, system_tools

CONFIG_FILE = "remote_mounts.json"
FSTAB_PATH = "/etc/fstab"
FSTAB_BACKUP = "/etc/fstab.nas-monitor.bak"
MOUNTINFO_PATH = "/proc/self/mountinfo"
BLOCK_BEGIN = "# BEGIN nas-monitor remote mounts (managed - edit in the dashboard)"
BLOCK_END = "# END nas-monitor remote mounts"
CREDS_SUBDIR = "remote-creds"

PROTOCOLS = ("smb", "nfs", "sshfs")
SMB_VERSIONS = ("auto", "1.0", "2.0", "2.1", "3.0", "3.1.1")
MOUNT_TIMEOUT = 40          # seconds for the mount command itself
FSTAB_MOUNT_TIMEOUT = 15    # x-systemd.mount-timeout, seconds
MAX_MOUNTS = 50
DEFAULT_SSH_KEY_USER = "nas-sync"

_NAME_MAX = 40
_HOST_RE = re.compile(r"^(?!-)[A-Za-z0-9_.-]{1,255}$")
_PATH_RE = re.compile(r"^/[A-Za-z0-9_./+@-]*$")
_SMB_PATH_RE = re.compile(r"^[A-Za-z0-9 _.$+()#@-]+(/[A-Za-z0-9 _.$+()#@-]+)*$")
_MOUNTPOINT_RE = re.compile(r"^/(mnt|srv)/[A-Za-z0-9_./-]+$")
_SSH_USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,31}$")
_ID_RE = re.compile(r"^[0-9a-f]{12}$")

_lock = threading.RLock()


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------


def _load() -> list[dict[str, Any]]:
    stored = state_store.load(CONFIG_FILE, default=None)
    items = stored.get("mounts") if isinstance(stored, dict) else None
    return [m for m in items if isinstance(m, dict) and _ID_RE.match(str(m.get("id", "")))] if isinstance(items, list) else []


def _save(mounts: list[dict[str, Any]]) -> dict[str, Any]:
    return state_store.save(CONFIG_FILE, {"mounts": mounts})


@contextmanager
def _locked() -> Iterator[None]:
    with _lock:
        yield


def _creds_dir() -> str:
    return os.path.join(state_store.STATE_DIR, CREDS_SUBDIR)


def _creds_path(mount_id: str) -> str:
    return os.path.join(_creds_dir(), mount_id)


def _write_creds(mount_id: str, username: str, password: str, domain: str) -> None:
    os.makedirs(_creds_dir(), mode=0o700, exist_ok=True)
    lines = [f"username={username}", f"password={password}"]
    if domain:
        lines.append(f"domain={domain}")
    path = _creds_path(mount_id)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write("\n".join(lines) + "\n")
    os.replace(tmp, path)


def _read_creds_password(mount_id: str) -> str | None:
    try:
        with open(_creds_path(mount_id), "r") as fh:
            for line in fh.read().splitlines():
                if line.startswith("password="):
                    return line[len("password="):]
    except OSError:
        return None
    return None


def _remove_creds(mount_id: str) -> None:
    try:
        os.unlink(_creds_path(mount_id))
    except OSError:
        pass


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------


def _bad(result: dict[str, Any], field: str) -> dict[str, Any]:
    return errors.fail(result, "remote_mounts.invalid_value", field=field)


def _clean_text(value: Any, max_len: int) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > max_len or not value.isprintable():
        return None
    return value


def _no_dotdot(path: str) -> bool:
    return ".." not in path.split("/")


def _validate(data: dict[str, Any], existing: dict[str, Any] | None, others: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """(clean record without id, None) or (None, error result). `existing`
    supplies defaults for the fields a partial update leaves out."""
    result: dict[str, Any] = {"success": False}
    base = dict(existing or {})

    def pick(key: str, default: Any = None) -> Any:
        return data[key] if key in data else base.get(key, default)

    rec: dict[str, Any] = {}

    name = _clean_text(pick("name"), _NAME_MAX)
    if name is None:
        return None, _bad(result, "name")
    if any(o["name"].lower() == name.lower() for o in others):
        return None, errors.fail(result, "remote_mounts.name_taken", name=name)
    rec["name"] = name

    protocol = pick("protocol")
    if protocol not in PROTOCOLS:
        return None, _bad(result, "protocol")
    rec["protocol"] = protocol

    host = pick("host")
    if not isinstance(host, str) or not _HOST_RE.match(host.strip()):
        return None, _bad(result, "host")
    rec["host"] = host.strip()

    remote = pick("remote_path")
    if not isinstance(remote, str):
        return None, _bad(result, "remote_path")
    remote = remote.strip()
    if protocol == "smb":
        remote = remote.strip("/")
        if not remote or len(remote) > 255 or not _SMB_PATH_RE.match(remote) or not _no_dotdot(remote):
            return None, _bad(result, "remote_path")
    else:
        if len(remote) > 255 or not _PATH_RE.match(remote) or not _no_dotdot(remote):
            return None, _bad(result, "remote_path")
        remote = remote.rstrip("/") or "/"
    rec["remote_path"] = remote

    mountpoint = pick("mountpoint")
    if not isinstance(mountpoint, str):
        return None, _bad(result, "mountpoint")
    mountpoint = mountpoint.strip().rstrip("/")
    if (len(mountpoint) > 200 or not _MOUNTPOINT_RE.match(mountpoint)
            or os.path.normpath(mountpoint) != mountpoint or not _no_dotdot(mountpoint)):
        return None, errors.fail(result, "remote_mounts.invalid_mountpoint")
    for other in others:
        om = other["mountpoint"]
        if mountpoint == om:
            return None, errors.fail(result, "remote_mounts.mountpoint_taken", mountpoint=mountpoint, name=other["name"])
        if mountpoint.startswith(om + "/") or om.startswith(mountpoint + "/"):
            return None, errors.fail(result, "remote_mounts.mountpoint_overlaps", mountpoint=mountpoint, name=other["name"])
    rec["mountpoint"] = mountpoint

    for key in ("read_only", "auto"):
        value = pick(key, key == "auto")
        if not isinstance(value, bool):
            return None, _bad(result, key)
        rec[key] = value

    if protocol == "smb":
        user = pick("smb_user", "")
        if not isinstance(user, str) or len(user) > 128 or not user.isprintable() or "," in user or "\n" in user:
            return None, _bad(result, "smb_user")
        domain = pick("smb_domain", "")
        if not isinstance(domain, str) or len(domain) > 128 or not domain.isprintable() or "," in domain:
            return None, _bad(result, "smb_domain")
        version = pick("smb_version", "auto")
        if version not in SMB_VERSIONS:
            return None, _bad(result, "smb_version")
        rec.update({"smb_user": user.strip(), "smb_domain": domain.strip(), "smb_version": version})
    elif protocol == "sshfs":
        ssh_user = pick("ssh_user")
        if not isinstance(ssh_user, str) or not _SSH_USER_RE.match(ssh_user):
            return None, _bad(result, "ssh_user")
        port = pick("ssh_port", 22)
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            return None, _bad(result, "ssh_port")
        key_user = pick("ssh_key_user", DEFAULT_SSH_KEY_USER)
        if not isinstance(key_user, str) or not _SSH_USER_RE.match(key_user):
            return None, _bad(result, "ssh_key_user")
        rec.update({"ssh_user": ssh_user, "ssh_port": port, "ssh_key_user": key_user})
    return rec, None


# --------------------------------------------------------------------------
# fstab
# --------------------------------------------------------------------------


def _fstab_escape(text: str) -> str:
    return text.replace("\\", "\\134").replace(" ", "\\040").replace("\t", "\\011")


def _ssh_key_path(key_user: str) -> str | None:
    from nas_monitor import ssh_keys

    try:
        if not ssh_keys.get_key_status(key_user).get("has_key"):
            return None
        return ssh_keys._key_paths(key_user)[0]
    except Exception:
        return None


def _protocol_options(m: dict[str, Any]) -> tuple[str, str, list[str]]:
    """(source, filesystem type, protocol-specific options) of a record."""
    protocol = m["protocol"]
    if protocol == "smb":
        source = "//" + m["host"] + "/" + m["remote_path"]
        opts = ["credentials=" + _creds_path(m["id"])] if m.get("smb_user") else ["guest"]
        if m.get("smb_version", "auto") != "auto":
            opts.append("vers=" + m["smb_version"])
        opts += ["iocharset=utf8"]
        return source, "cifs", opts
    if protocol == "nfs":
        return m["host"] + ":" + m["remote_path"], "nfs", ["soft", "timeo=100", "retrans=3"]
    source = f"{m['ssh_user']}@{m['host']}:{m['remote_path']}"
    key = _ssh_key_path(m.get("ssh_key_user", DEFAULT_SSH_KEY_USER)) or ""
    opts = [
        f"IdentityFile={key}", f"port={m.get('ssh_port', 22)}", "reconnect", "ServerAliveInterval=15",
        "ServerAliveCountMax=3", "StrictHostKeyChecking=accept-new", "BatchMode=yes", "allow_other",
    ]
    return source, "fuse.sshfs", opts


def fstab_line(m: dict[str, Any]) -> str:
    """The one fstab line for a record."""
    common = [f"x-systemd.mount-timeout={FSTAB_MOUNT_TIMEOUT}", "_netdev", "nofail"]
    if not m.get("auto", True):
        common.append("noauto")
    common.append("ro" if m.get("read_only") else "rw")
    source, fstype, opts = _protocol_options(m)
    return f"{_fstab_escape(source)} {_fstab_escape(m['mountpoint'])} {fstype} {','.join(opts + common)} 0 0"


def _render_block(mounts: list[dict[str, Any]]) -> str:
    if not mounts:
        return ""
    return "\n".join([BLOCK_BEGIN] + [fstab_line(m) for m in mounts] + [BLOCK_END]) + "\n"


def _strip_block(text: str) -> str:
    out, inside = [], False
    for line in text.splitlines():
        if line.strip() == BLOCK_BEGIN:
            inside = True
            continue
        if inside:
            if line.strip() == BLOCK_END:
                inside = False
            continue
        out.append(line)
    return "\n".join(out).rstrip("\n") + "\n" if out else ""


def write_fstab(mounts: list[dict[str, Any]]) -> dict[str, Any]:
    """Rewrite the managed block (and only it). The first time, the
    original fstab is copied to FSTAB_BACKUP."""
    result: dict[str, Any] = {"success": False}
    try:
        try:
            with open(FSTAB_PATH, "r") as fh:
                current = fh.read()
        except FileNotFoundError:
            current = ""
        if current and not os.path.exists(FSTAB_BACKUP):
            with open(FSTAB_BACKUP, "w") as fh:
                fh.write(current)
        new = _strip_block(current)
        block = _render_block(mounts)
        if block:
            new = (new + "\n" if new and not new.endswith("\n\n") else new) + block
        if new == current:
            result["success"] = True
            return result
        tmp = FSTAB_PATH + ".nas-monitor.tmp"
        with open(tmp, "w") as fh:
            fh.write(new)
        os.chmod(tmp, 0o644)
        os.replace(tmp, FSTAB_PATH)
    except OSError as exc:
        return errors.fail(result, "remote_mounts.fstab_failed", path=FSTAB_PATH, detail=str(exc))
    system_tools.run(["systemctl", "daemon-reload"], timeout=20)
    result["success"] = True
    return result


# --------------------------------------------------------------------------
# Live state
# --------------------------------------------------------------------------


def _unescape_mountinfo(text: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda mo: chr(int(mo.group(1), 8)), text)


def mounted_points() -> set[str]:
    try:
        with open(MOUNTINFO_PATH, "r") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return set()
    points = set()
    for line in lines:
        parts = line.split()
        if len(parts) > 4:
            points.add(_unescape_mountinfo(parts[4]))
    return points


def _usage(mountpoint: str) -> dict[str, int] | None:
    """Size/used/free via df with a short timeout, so that a hung remote
    cannot hang the dashboard's request."""
    code, out, _ = system_tools.run(["df", "-Pk", mountpoint], timeout=5)
    if code != 0:
        return None
    rows = out.strip().splitlines()
    if len(rows) < 2:
        return None
    cols = rows[-1].split()
    try:
        total, used, free = (int(cols[1]) * 1024, int(cols[2]) * 1024, int(cols[3]) * 1024)
    except (IndexError, ValueError):
        return None
    return {"total_bytes": total, "used_bytes": used, "available_bytes": free}


def _public(m: dict[str, Any], mounted: set[str], with_usage: bool) -> dict[str, Any]:
    is_mounted = m["mountpoint"] in mounted
    out = {k: v for k, v in m.items()}
    out["password_set"] = bool(m["protocol"] == "smb" and m.get("smb_user") and _read_creds_password(m["id"]))
    out["mounted"] = is_mounted
    out["usage"] = _usage(m["mountpoint"]) if is_mounted and with_usage else None
    return out


def list_mounts(with_usage: bool = True) -> dict[str, Any]:
    mounted = mounted_points()
    return {"success": True, "mounts": [_public(m, mounted, with_usage) for m in _load()]}


def get_mount(mount_id: str) -> dict[str, Any] | None:
    return next((m for m in _load() if m["id"] == mount_id), None)


def is_mounted(m: dict[str, Any]) -> bool:
    return m["mountpoint"] in mounted_points()


def down_mounts() -> list[dict[str, Any]]:
    """Records that should be mounted (mount at boot) but are not - what
    the alert engine reports."""
    mounted = mounted_points()
    return [m for m in _load() if m.get("auto", True) and m["mountpoint"] not in mounted]


# --------------------------------------------------------------------------
# Mount / unmount
# --------------------------------------------------------------------------


def _prepare_mountpoint(mountpoint: str) -> dict[str, Any] | None:
    """Create the directory; refuse anything that is not an empty directory
    (mounting over files hides them)."""
    try:
        if os.path.islink(mountpoint):
            return errors.fail({"success": False}, "remote_mounts.mountpoint_not_empty", mountpoint=mountpoint)
        if os.path.isdir(mountpoint):
            if mountpoint not in mounted_points() and os.listdir(mountpoint):
                return errors.fail({"success": False}, "remote_mounts.mountpoint_not_empty", mountpoint=mountpoint)
        elif os.path.exists(mountpoint):
            return errors.fail({"success": False}, "remote_mounts.mountpoint_not_empty", mountpoint=mountpoint)
        else:
            os.makedirs(mountpoint, mode=0o755, exist_ok=True)
    except OSError as exc:
        return errors.io_failed({"success": False}, exc, mountpoint)
    return None


def mount(mount_id: str) -> dict[str, Any]:
    result: dict[str, Any] = {"success": False}
    m = get_mount(mount_id)
    if m is None:
        return errors.fail(result, "remote_mounts.not_found")
    if is_mounted(m):
        result["success"] = True
        return result
    blocked = _prepare_mountpoint(m["mountpoint"])
    if blocked:
        return blocked
    if m["protocol"] == "sshfs" and _ssh_key_path(m.get("ssh_key_user", DEFAULT_SSH_KEY_USER)) is None:
        return errors.fail(result, "remote_mounts.no_ssh_key", user=m.get("ssh_key_user", DEFAULT_SSH_KEY_USER))
    mount_bin = system_tools.find_binary("mount")
    if mount_bin is None:
        return errors.tool_missing(result, "mount")
    code, out, err = system_tools.run([mount_bin, m["mountpoint"]], timeout=MOUNT_TIMEOUT)
    if code != 0 or not is_mounted(m):
        detail = (err or out or f"mount exited {code}").strip()[:400]
        return errors.fail(result, "remote_mounts.mount_failed", name=m["name"], detail=detail)
    result["success"] = True
    return result


def unmount(mount_id: str) -> dict[str, Any]:
    result: dict[str, Any] = {"success": False}
    m = get_mount(mount_id)
    if m is None:
        return errors.fail(result, "remote_mounts.not_found")
    if not is_mounted(m):
        result["success"] = True
        return result
    umount_bin = system_tools.find_binary("umount")
    if umount_bin is None:
        return errors.tool_missing(result, "umount")
    code, out, err = system_tools.run([umount_bin, m["mountpoint"]], timeout=MOUNT_TIMEOUT)
    if code != 0 and is_mounted(m):
        detail = (err or out or f"umount exited {code}").strip()[:400]
        return errors.fail(result, "remote_mounts.unmount_failed", name=m["name"], detail=detail)
    result["success"] = True
    return result


# --------------------------------------------------------------------------
# CRUD
# --------------------------------------------------------------------------


def _password_from(data: dict[str, Any]) -> tuple[str | None, bool]:
    """(new password or None, clear flag)"""
    password = data.get("password")
    clear = data.get("clear_password") is True
    if isinstance(password, str) and password:
        return password, False
    return None, clear


def _password_ok(password: str) -> bool:
    return len(password) <= 256 and "\n" not in password and "\r" not in password and "\x00" not in password


def create(data: dict[str, Any]) -> dict[str, Any]:
    """Add a mount, register it in fstab and try to mount it. The record
    is kept even if the mount itself fails (the remote may simply be off);
    that is reported as a warning, not as a failed save."""
    result: dict[str, Any] = {"success": False}
    with _locked():
        mounts = _load()
        if len(mounts) >= MAX_MOUNTS:
            return errors.fail(result, "remote_mounts.too_many", max=MAX_MOUNTS)
        rec, err = _validate(data, None, mounts)
        if err:
            return err
        password, _ = _password_from(data)
        if password is not None and not _password_ok(password):
            return _bad(result, "password")
        if rec["protocol"] == "sshfs" and _ssh_key_path(rec["ssh_key_user"]) is None:
            return errors.fail(result, "remote_mounts.no_ssh_key", user=rec["ssh_key_user"])
        blocked = _prepare_mountpoint(rec["mountpoint"])
        if blocked:
            return blocked
        rec["id"] = secrets.token_hex(6)
        if rec["protocol"] == "smb" and rec["smb_user"]:
            try:
                _write_creds(rec["id"], rec["smb_user"], password or "", rec["smb_domain"])
            except OSError as exc:
                return errors.io_failed(result, exc, _creds_path(rec["id"]))
        mounts.append(rec)
        fstab = write_fstab(mounts)
        if not fstab["success"]:
            _remove_creds(rec["id"])
            return fstab
        saved = _save(mounts)
        if not saved["success"]:
            _remove_creds(rec["id"])
            write_fstab(mounts[:-1])
            return errors.fail(result, "remote_mounts.save_failed", detail=saved.get("error") or "")
    result["success"] = True
    result["id"] = rec["id"]
    attempt = mount(rec["id"])
    result["mounted"] = attempt["success"]
    if not attempt["success"]:
        result["mount_error"] = {"error_code": attempt["error_code"], "error_context": attempt.get("error_context", {})}
    return result


def update(mount_id: str, data: dict[str, Any]) -> dict[str, Any]:
    """Change a mount. A mounted one is unmounted, changed and mounted
    again; if it is busy the change is refused and nothing is altered."""
    result: dict[str, Any] = {"success": False}
    with _locked():
        mounts = _load()
        current = next((m for m in mounts if m["id"] == mount_id), None)
        if current is None:
            return errors.fail(result, "remote_mounts.not_found")
        others = [m for m in mounts if m["id"] != mount_id]
        rec, err = _validate(data, current, others)
        if err:
            return err
        password, clear = _password_from(data)
        if password is not None and not _password_ok(password):
            return _bad(result, "password")
        if rec["protocol"] == "sshfs" and _ssh_key_path(rec["ssh_key_user"]) is None:
            return errors.fail(result, "remote_mounts.no_ssh_key", user=rec["ssh_key_user"])
        rec["id"] = mount_id
        was_mounted = is_mounted(current)
        if was_mounted:
            down = unmount(mount_id)
            if not down["success"]:
                return down
        if rec["mountpoint"] != current["mountpoint"]:
            blocked = _prepare_mountpoint(rec["mountpoint"])
            if blocked:
                if was_mounted:
                    mount(mount_id)
                return blocked
        if rec["protocol"] == "smb" and rec["smb_user"]:
            keep = _read_creds_password(mount_id) if password is None and not clear else None
            try:
                _write_creds(mount_id, rec["smb_user"], password if password is not None else (keep or ""), rec["smb_domain"])
            except OSError as exc:
                return errors.io_failed(result, exc, _creds_path(mount_id))
        else:
            _remove_creds(mount_id)
        new_mounts = [rec if m["id"] == mount_id else m for m in mounts]
        fstab = write_fstab(new_mounts)
        if not fstab["success"]:
            return fstab
        saved = _save(new_mounts)
        if not saved["success"]:
            return errors.fail(result, "remote_mounts.save_failed", detail=saved.get("error") or "")
        if rec["mountpoint"] != current["mountpoint"]:
            _rmdir_if_empty(current["mountpoint"])
    result["success"] = True
    result["mounted"] = False
    if was_mounted or rec["auto"]:
        attempt = mount(mount_id)
        result["mounted"] = attempt["success"]
        if not attempt["success"]:
            result["mount_error"] = {"error_code": attempt["error_code"], "error_context": attempt.get("error_context", {})}
    return result


def _rmdir_if_empty(path: str) -> None:
    try:
        if path not in mounted_points():
            os.rmdir(path)
    except OSError:
        pass


def delete(mount_id: str) -> dict[str, Any]:
    """Unmount, drop the fstab line and credentials, remove the record.
    The remote data is never touched; the local mount point directory is
    removed only if it is empty."""
    result: dict[str, Any] = {"success": False}
    with _locked():
        mounts = _load()
        current = next((m for m in mounts if m["id"] == mount_id), None)
        if current is None:
            return errors.fail(result, "remote_mounts.not_found")
        down = unmount(mount_id)
        if not down["success"]:
            return down
        remaining = [m for m in mounts if m["id"] != mount_id]
        fstab = write_fstab(remaining)
        if not fstab["success"]:
            return fstab
        saved = _save(remaining)
        if not saved["success"]:
            write_fstab(mounts)
            return errors.fail(result, "remote_mounts.save_failed", detail=saved.get("error") or "")
        _remove_creds(mount_id)
        _rmdir_if_empty(current["mountpoint"])
    result["success"] = True
    return result


# --------------------------------------------------------------------------
# Browsing what a remote machine offers (SMB shares / NFS exports)
# --------------------------------------------------------------------------

DISCOVER_TIMEOUT = 20
_SMB_MAX_PROTOCOL = {"1.0": "NT1", "2.0": "SMB2", "2.1": "SMB2", "3.0": "SMB3", "3.1.1": "SMB3"}
_SMB_AUTH_ERRORS = ("NT_STATUS_LOGON_FAILURE", "NT_STATUS_ACCESS_DENIED", "NT_STATUS_WRONG_PASSWORD", "NT_STATUS_ACCOUNT_DISABLED",
                    "NT_STATUS_PASSWORD_EXPIRED", "NT_STATUS_ACCOUNT_LOCKED_OUT")
_UNREACHABLE_HINTS = ("NT_STATUS_HOST_UNREACHABLE", "NT_STATUS_CONNECTION_REFUSED", "NT_STATUS_UNSUCCESSFUL", "NT_STATUS_IO_TIMEOUT",
                      "NT_STATUS_BAD_NETWORK_NAME", "Connection refused", "timed out", "No route to host", "Name or service not known",
                      "Unable to connect", "RPC: Timed out", "Connection timed out", "not known", "Network is unreachable")


def _discover_failure(result: dict[str, Any], code: int, out: str, err: str) -> dict[str, Any]:
    text = f"{err}\n{out}"
    if any(marker in text for marker in _SMB_AUTH_ERRORS):
        return errors.fail(result, "remote_mounts.discover_auth_failed")
    if code == 124 or any(hint in text for hint in _UNREACHABLE_HINTS):
        return errors.fail(result, "remote_mounts.discover_unreachable")
    detail = (err.strip() or out.strip() or f"exit code {code}").splitlines()[-1][:200]
    return errors.fail(result, "remote_mounts.discover_failed", detail=detail)


def _parse_smb_list(output: str) -> list[dict[str, str]]:
    shares = []
    for line in output.splitlines():
        parts = line.split("|", 2)
        if len(parts) >= 2 and parts[0] == "Disk":
            name = parts[1].strip()
            if name and not name.endswith("$"):
                shares.append({"name": name, "comment": parts[2].strip() if len(parts) > 2 else ""})
    return sorted(shares, key=lambda x: x["name"].lower())


def _parse_nfs_exports(output: str) -> list[dict[str, str]]:
    exports = []
    for line in output.splitlines():
        line = line.strip()
        if not line.startswith("/"):
            continue
        parts = line.split(None, 1)
        exports.append({"name": parts[0], "comment": parts[1].strip() if len(parts) > 1 else ""})
    return sorted(exports, key=lambda x: x["name"])


def discover(data: dict[str, Any]) -> dict[str, Any]:
    """List the SMB shares / NFS exports a host offers, so the dialog can
    offer them instead of making the user type paths. Credentials come from
    the form, or - when editing and the password field is left empty - from
    the stored ones. The password only ever travels in the environment of
    smbclient, never in argv or the log."""
    result: dict[str, Any] = {"success": False}
    protocol = data.get("protocol")
    host = data.get("host")
    if protocol not in ("smb", "nfs"):
        return _bad(result, "protocol")
    if not isinstance(host, str) or not _HOST_RE.match(host.strip()):
        return _bad(result, "host")
    host = host.strip()

    if protocol == "nfs":
        binary = system_tools.find_binary("showmount")
        if not binary:
            return errors.tool_missing(result, "showmount")
        code, out, err = system_tools.run([binary, "-e", "--no-headers", host], timeout=DISCOVER_TIMEOUT)
        if code != 0:
            return _discover_failure(result, code, out, err)
        result.update(success=True, shares=_parse_nfs_exports(out))
        return result

    binary = system_tools.find_binary("smbclient")
    if not binary:
        return errors.tool_missing(result, "smbclient")
    user = data.get("smb_user") or ""
    if not isinstance(user, str) or len(user) > 128 or not user.isprintable() or "," in user:
        return _bad(result, "smb_user")
    user = user.strip()
    domain = data.get("smb_domain") or ""
    if not isinstance(domain, str) or len(domain) > 128 or not domain.isprintable() or "," in domain:
        return _bad(result, "smb_domain")
    domain = domain.strip()
    version = data.get("smb_version") or "auto"
    if version not in SMB_VERSIONS:
        return _bad(result, "smb_version")
    password = data.get("password") if isinstance(data.get("password"), str) else ""
    mount_id = data.get("mount_id")
    task_id = data.get("task_id")
    if not password and isinstance(mount_id, str) and _ID_RE.match(mount_id):
        password = _read_creds_password(mount_id) or ""
    elif not password and isinstance(task_id, str) and _ID_RE.match(task_id):
        password = _read_creds_password(f"task-{task_id}") or ""
    if not _password_ok(password):
        return _bad(result, "password")

    cmd = [binary, "-L", f"//{host}", "-g", "--timeout=15"]
    if version in _SMB_MAX_PROTOCOL:
        cmd += ["-m", _SMB_MAX_PROTOCOL[version]]
    env: dict[str, str] = {}
    if user:
        cmd += ["-U", f"{domain}\\{user}" if domain else user]
        env["PASSWD"] = password
    else:
        cmd.append("-N")
    code, out, err = system_tools.run(cmd, timeout=DISCOVER_TIMEOUT, extra_env=env or None)
    shares = _parse_smb_list(out)
    if code != 0 and not shares:
        return _discover_failure(result, code, out, err)
    result.update(success=True, shares=shares)
    return result


# --------------------------------------------------------------------------
# One-off remote locations (used by scheduled tasks): the same kind of record
# as a remote disk, but mounted only for the length of a run, in a private
# directory under /run, never written to fstab.
# --------------------------------------------------------------------------

RUN_MOUNT_DIR = "/run/nas-monitor"
ENDPOINT_FIELDS = ("protocol", "host", "remote_path", "smb_user", "smb_domain", "smb_version", "ssh_user", "ssh_port", "ssh_key_user")


def validate_endpoint(data: Any, existing: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """(clean endpoint, None) or (None, error). Same rules as a remote disk
    (it borrows _validate), minus everything about where it is mounted."""
    if not isinstance(data, dict):
        return None, _bad({"success": False}, "endpoint")
    merged = {k: data[k] for k in ENDPOINT_FIELDS if k in data}
    merged.update(name="endpoint", mountpoint="/srv/endpoint", auto=False, read_only=False)
    base = dict(existing or {})
    base.update(name="endpoint", mountpoint="/srv/endpoint", auto=False, read_only=False)
    rec, err = _validate(merged, base, [])
    if err:
        return None, err
    for key in ("name", "mountpoint", "auto", "read_only"):
        rec.pop(key, None)
    return rec, None


def endpoint_record(key: str, endpoint: dict[str, Any], mountpoint: str | None = None) -> dict[str, Any]:
    """A mount-like record for an endpoint; `key` names its credentials file."""
    return {**endpoint, "id": key, "name": f"{endpoint['host']}:{endpoint['remote_path']}",
            "mountpoint": mountpoint or os.path.join(RUN_MOUNT_DIR, key), "read_only": False, "auto": False}


def write_endpoint_password(key: str, endpoint: dict[str, Any], password: str) -> None:
    _write_creds(key, endpoint.get("smb_user", ""), password, endpoint.get("smb_domain", ""))


def endpoint_password_set(key: str, endpoint: dict[str, Any]) -> bool:
    return bool(endpoint.get("protocol") == "smb" and endpoint.get("smb_user") and _read_creds_password(key))


def endpoint_password_ok(password: str) -> bool:
    return _password_ok(password)


def remove_endpoint_password(key: str) -> None:
    _remove_creds(key)


def temp_mount(m: dict[str, Any]) -> dict[str, Any]:
    """Mount a one-off record at its private mount point."""
    result: dict[str, Any] = {"success": False}
    if is_mounted(m):
        result["success"] = True
        return result
    try:
        os.makedirs(os.path.dirname(m["mountpoint"]), mode=0o700, exist_ok=True)
        os.makedirs(m["mountpoint"], mode=0o700, exist_ok=True)
    except OSError as exc:
        return errors.io_failed(result, exc, m["mountpoint"])
    if m["protocol"] == "sshfs" and _ssh_key_path(m.get("ssh_key_user", DEFAULT_SSH_KEY_USER)) is None:
        return errors.fail(result, "remote_mounts.no_ssh_key", user=m.get("ssh_key_user", DEFAULT_SSH_KEY_USER))
    mount_bin = system_tools.find_binary("mount")
    if mount_bin is None:
        return errors.tool_missing(result, "mount")
    source, fstype, opts = _protocol_options(m)
    code, out, err = system_tools.run([mount_bin, "-t", fstype, "-o", ",".join(opts + ["rw"]), source, m["mountpoint"]], timeout=MOUNT_TIMEOUT)
    if code != 0 or not is_mounted(m):
        detail = (err or out or f"mount exited {code}").strip()[:400]
        return errors.fail(result, "remote_mounts.mount_failed", name=m["name"], detail=detail)
    result["success"] = True
    return result


def temp_unmount(m: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {"success": False}
    if is_mounted(m):
        umount_bin = system_tools.find_binary("umount")
        if umount_bin is None:
            return errors.tool_missing(result, "umount")
        code, out, err = system_tools.run([umount_bin, m["mountpoint"]], timeout=MOUNT_TIMEOUT)
        if code != 0 and is_mounted(m):
            detail = (err or out or f"umount exited {code}").strip()[:400]
            return errors.fail(result, "remote_mounts.unmount_failed", name=m["name"], detail=detail)
    _rmdir_if_empty(m["mountpoint"])
    result["success"] = True
    return result
