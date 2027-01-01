"""
nas_monitor.config_backup
----------------------------
Backup of everything this tool configures that is NOT stored on the data
disks themselves, plus a restore for a freshly reinstalled system:

  - panel state (/etc/nas-monitor: admin account, session key, TLS cert,
    operations log, layout, alert settings incl. the SMTP password and ntfy token, remote-mount credentials, ...)
  - Samba: smb.conf, the managed shares file, the SMB password database
    (NT hashes, via pdbedit) - so SMB passwords survive too
  - system users and groups the tool manages (uid/gid, display name,
    shell, memberships), the sync account's SSH keys
  - /etc/fstab, /etc/mdadm/mdadm.conf, /etc/hostname (for reference; the
    restore only appends missing /srv mounts to fstab)

Create:   dashboard -> account -> "Download configuration backup"
Restore:  sudo /opt/nas-monitor/venv/bin/python -m nas_monitor.config_backup restore FILE
          (prints a plan and changes nothing; add --apply to do it)

Restore is deliberately a command-line tool, not a button: it creates
accounts and overwrites credentials, and is used exactly when the panel
itself may not be running.

The archive contains secrets (admin password hash, session-signing key,
TLS private key, SMB hashes, SSH private keys, SMTP password, ntfy token) - treat it like a password
file. It is only ever created on an explicit authenticated request and
never written to the server's disk by the panel.
"""

from __future__ import annotations

import argparse
import grp
import io
import json
import os
import pwd
import shutil
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from typing import Any, Callable

from nas_monitor import network, smb_shares, state_store, system_tools, users

BACKUP_FORMAT = 1
MANIFEST = "manifest.json"
# Live runtime bookkeeping, meaningless on another system: restoring it would
# resurrect stale "active alerts" until the next check clears them.
_RUNTIME_STATE = {"alerts_state.json"}

FSTAB = "/etc/fstab"
MDADM_CONF = "/etc/mdadm/mdadm.conf"
HOSTNAME_FILE = "/etc/hostname"
SSH_ACCOUNT = "nas-sync"

# Plain files copied as-is, archive name -> system path.
def _reference_files() -> dict[str, str]:
    return {
        "files/smb.conf": smb_shares.MAIN_SMB_CONF,
        "files/nas-monitor-shares.conf": smb_shares.MANAGED_CONF_PATH,
        "files/fstab": FSTAB,
        "files/mdadm.conf": MDADM_CONF,
        "files/hostname": HOSTNAME_FILE,
    }


def _read_bytes(path: str) -> bytes | None:
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes, mode: int = 0o600) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    info.mtime = int(time.time())
    tar.addfile(info, io.BytesIO(data))


def _primary_group_name(gid: int) -> str | None:
    try:
        return grp.getgrgid(gid).gr_name
    except KeyError:
        return None


def build_manifest() -> dict[str, Any]:
    user_list = users.list_system_users()
    for u in user_list:
        u["primary_group"] = _primary_group_name(u.get("gid", -1))
    return {
        "format": BACKUP_FORMAT,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "hostname": network.get_hostname(),
        "users": user_list,
        "groups": users.list_system_groups(),
    }


def _samba_export() -> bytes | None:
    pdbedit = system_tools.find_binary("pdbedit")
    if pdbedit is None:
        return None
    code, out, _ = system_tools.run([pdbedit, "-L", "-w"])
    return out.encode() if code == 0 and out.strip() else None


def create_archive() -> bytes:
    """The whole backup as one .tar.gz, in memory."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        _add_bytes(tar, MANIFEST, json.dumps(build_manifest(), indent=2).encode())

        if os.path.isdir(state_store.STATE_DIR):
            for root, _dirs, names in os.walk(state_store.STATE_DIR):
                for name in names:
                    full = os.path.join(root, name)
                    if name.endswith((".tmp", ".lock")) or name in _RUNTIME_STATE or name.startswith("task_run_"):
                        continue
                    data = _read_bytes(full)
                    if data is not None:
                        rel = os.path.relpath(full, state_store.STATE_DIR)
                        _add_bytes(tar, f"state/{rel}", data)

        for arc_name, path in _reference_files().items():
            data = _read_bytes(path)
            if data is not None:
                _add_bytes(tar, arc_name, data, 0o644)

        samba = _samba_export()
        if samba is not None:
            _add_bytes(tar, "samba/passdb.txt", samba)

        try:
            ssh_dir = os.path.join(pwd.getpwnam(SSH_ACCOUNT).pw_dir, ".ssh")
        except KeyError:
            ssh_dir = None
        if ssh_dir and os.path.isdir(ssh_dir):
            for name in sorted(os.listdir(ssh_dir)):
                data = _read_bytes(os.path.join(ssh_dir, name))
                if data is not None:
                    _add_bytes(tar, f"ssh/{name}", data)
    return buf.getvalue()


def suggested_filename() -> str:
    host = "".join(c for c in network.get_hostname() if c.isalnum() or c in "-_") or "nas"
    return f"nas-monitor-backup-{host}-{datetime.now().strftime('%Y%m%d-%H%M')}.tar.gz"


# --------------------------------------------------------------------
# Restore
# --------------------------------------------------------------------

def _load_archive(path: str) -> tuple[dict[str, Any], dict[str, bytes]]:
    files: dict[str, bytes] = {}
    with tarfile.open(path, "r:gz") as tar:
        for member in tar.getmembers():
            # Only plain files, no path tricks - a backup is untrusted
            # input until proven otherwise.
            if not member.isfile() or member.name.startswith("/") or ".." in member.name.split("/"):
                continue
            fh = tar.extractfile(member)
            if fh is not None:
                files[member.name] = fh.read()
    if MANIFEST not in files:
        raise ValueError("not a nas-monitor backup (manifest.json missing)")
    manifest = json.loads(files[MANIFEST])
    if manifest.get("format") != BACKUP_FORMAT:
        raise ValueError(f"unsupported backup format {manifest.get('format')!r}")
    return manifest, files


def _group_exists(name: str) -> bool:
    try:
        grp.getgrnam(name)
        return True
    except KeyError:
        return False


def _gid_taken(gid: int) -> bool:
    try:
        grp.getgrgid(gid)
        return True
    except KeyError:
        return False


def _uid_taken(uid: int) -> bool:
    try:
        pwd.getpwuid(uid)
        return True
    except KeyError:
        return False


def restore(archive: str, apply: bool = False, out: Callable[[str], None] = print) -> int:
    """Plan (apply=False) or perform (apply=True) the restore. Returns a
    process exit code: 0 ok, 1 something failed or was skipped."""
    manifest, files = _load_archive(archive)
    problems = 0
    mode = "DO" if apply else "PLAN"

    def step(msg: str) -> None:
        out(f"[{mode}] {msg}")

    def run(cmd: list[str]) -> bool:
        step("  $ " + " ".join(cmd))
        if not apply:
            return True
        code, _o, err = system_tools.run(cmd)
        if code != 0:
            out(f"       FAILED ({code}): {err.strip()}")
            return False
        return True

    out(f"Backup from {manifest.get('created_at')} (host {manifest.get('hostname')}), "
        f"{len(manifest.get('users', []))} users, {len(manifest.get('groups', []))} groups.")

    groupadd = system_tools.find_binary("groupadd")
    useradd = system_tools.find_binary("useradd")
    gpasswd = system_tools.find_binary("gpasswd")
    if not (groupadd and useradd and gpasswd):
        out("groupadd/useradd/gpasswd not found - cannot restore accounts.")
        return 1

    # 1. groups
    for g in manifest.get("groups", []):
        if _group_exists(g["name"]):
            continue
        cmd = [groupadd]
        if not _gid_taken(g["gid"]):
            cmd += ["-g", str(g["gid"])]
        else:
            out(f"  note: gid {g['gid']} already used by another group - {g['name']} gets a new one")
        step(f"create group {g['name']}")
        problems += 0 if run(cmd + [g["name"]]) else 1

    # 2. users (SMB-only accounts: nologin shell, no password - SMB
    #    passwords come back in step 4)
    for u in manifest.get("users", []):
        if users.user_exists(u["username"]):
            continue
        cmd = [useradd, "-c", u.get("display_name") or u["username"], "-s", u.get("shell") or users.default_nologin_shell()]
        if not _uid_taken(u["uid"]):
            cmd += ["-u", str(u["uid"])]
        else:
            out(f"  note: uid {u['uid']} already used - {u['username']} gets a new one (file ownership may need fixing)")
        if os.path.isdir(u.get("home") or ""):
            cmd.append("-M")
        else:
            cmd.append("-m")
        pg = u.get("primary_group")
        if pg and pg != u["username"] and _group_exists(pg):
            cmd += ["-g", pg]
        else:
            cmd.append("-U")
        step(f"create user {u['username']}")
        problems += 0 if run(cmd + [u["username"]]) else 1

    # 3. memberships
    for g in manifest.get("groups", []):
        for member in g.get("members", []):
            if apply and not users.user_exists(member):
                continue
            step(f"add {member} to {g['name']}")
            problems += 0 if run([gpasswd, "-a", member, g["name"]]) else 1

    # 4. Samba passwords
    passdb = files.get("samba/passdb.txt")
    pdbedit = system_tools.find_binary("pdbedit")
    if passdb and pdbedit:
        step("import SMB accounts and passwords")
        if apply:
            fd, tmp = tempfile.mkstemp(prefix="nas-monitor-passdb-")
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(passdb)
                problems += 0 if run([pdbedit, "-i", f"smbpasswd:{tmp}"]) else 1
            finally:
                os.unlink(tmp)
        else:
            run([pdbedit, "-i", "smbpasswd:<passdb.txt>"])
    elif passdb:
        out("  pdbedit not installed - SMB passwords not restored (install samba first).")
        problems += 1

    # 5. Samba shares definition
    shares = files.get("files/nas-monitor-shares.conf")
    if shares:
        step(f"restore {smb_shares.MANAGED_CONF_PATH}")
        if apply:
            problems += 0 if _write_with_backup(smb_shares.MANAGED_CONF_PATH, shares, 0o644, out) else 1
        out(f"  note: {smb_shares.MAIN_SMB_CONF} is NOT overwritten - the first share change in the panel re-adds its include line if needed.")

    # 6. panel state
    for name, data in sorted(files.items()):
        if not name.startswith("state/"):
            continue
        target = os.path.join(state_store.STATE_DIR, name[len("state/"):])
        step(f"restore {target}")
        if apply:
            problems += 0 if _write_with_backup(target, data, 0o600, out) else 1

    # 6b. remote mounts: the fstab block is derived from the restored records
    if any(n == f"state/{remote_mounts_file()}" for n in files):
        step("fstab: regenerate the remote mounts block from the restored records")
        if apply:
            from nas_monitor import remote_mounts
            res = remote_mounts.write_fstab(remote_mounts._load())
            if not res["success"]:
                out(f"       FAILED: {res.get('error_context', {}).get('detail', '')}")
                problems += 1

    # 6c. scheduled tasks: the systemd units are not in the archive, they are
    # rebuilt from the restored records (run history is deliberately not kept)
    if any(n == f"state/{tasks_file()}" for n in files):
        step("systemd: recreate the timers of the restored scheduled tasks")
        if apply:
            from nas_monitor import scheduler
            for task in scheduler._load():
                res = scheduler.apply_units(task)
                if not res["success"]:
                    out(f"       FAILED {task['name']}: {res.get('error_context', {}).get('detail', '')}")
                    problems += 1

    # 7. missing /srv mounts in fstab (appended, never replaced)
    problems += _restore_fstab(files.get("files/fstab"), apply, step, out)

    # 8. sync account SSH keys
    try:
        ssh_dir = os.path.join(pwd.getpwnam(SSH_ACCOUNT).pw_dir, ".ssh")
    except KeyError:
        ssh_dir = None
    ssh_files = {n[4:]: d for n, d in files.items() if n.startswith("ssh/")}
    if ssh_files and ssh_dir:
        for name, data in ssh_files.items():
            step(f"restore {os.path.join(ssh_dir, name)}")
            if apply:
                os.makedirs(ssh_dir, mode=0o700, exist_ok=True)
                fmode = 0o644 if name.endswith(".pub") or name == "known_hosts" else 0o600
                problems += 0 if _write_with_backup(os.path.join(ssh_dir, name), data, fmode, out) else 1
                try:
                    st = pwd.getpwnam(SSH_ACCOUNT)
                    os.chown(os.path.join(ssh_dir, name), st.pw_uid, st.pw_gid)
                except OSError:
                    pass
    elif ssh_files:
        out(f"  account {SSH_ACCOUNT} does not exist here - SSH keys not restored.")

    out("")
    if not apply:
        out("Nothing was changed. Run again with --apply to perform the steps above.")
    else:
        out("Done. Now: sudo systemctl reload smbd && sudo systemctl restart nas-monitor")
        out("Arrays are not restored from this backup - they are re-assembled by mdadm from the disks themselves.")
        if problems:
            out(f"{problems} step(s) failed - see the FAILED lines above.")
    return 1 if problems else 0


def _write_with_backup(path: str, data: bytes, mode: int, out: Callable[[str], None]) -> bool:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.exists(path):
            shutil.copy2(path, path + ".pre-restore")
        tmp = path + ".restore-tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
        return True
    except OSError as exc:
        out(f"       FAILED: {exc}")
        return False


def _fstab_key(line: str) -> str | None:
    parts = line.split()
    return parts[0] if len(parts) >= 2 and not line.lstrip().startswith("#") else None


def _restore_fstab(backed_up: bytes | None, apply: bool, step: Callable[[str], None], out: Callable[[str], None]) -> int:
    if not backed_up:
        return 0
    current = (_read_bytes(FSTAB) or b"").decode(errors="replace")
    have = {_fstab_key(l) for l in current.splitlines()} - {None}
    missing = []
    from nas_monitor import remote_mounts

    # The remote-mount block is regenerated from the restored records
    # (step 6b), never copied line by line.
    for line in remote_mounts._strip_block(backed_up.decode(errors="replace")).splitlines():
        parts = line.split()
        if len(parts) >= 2 and not line.lstrip().startswith("#") and parts[1].startswith(f"{users_mount_base()}/") and parts[0] not in have:
            missing.append(line)
    if not missing:
        return 0
    for line in missing:
        step(f"fstab: add  {line}")
    if not apply:
        return 0
    try:
        with open(FSTAB, "a", encoding="utf-8") as fh:
            if current and not current.endswith("\n"):
                fh.write("\n")
            fh.write("\n".join(missing) + "\n")
        for line in missing:
            os.makedirs(line.split()[1], exist_ok=True)
    except OSError as exc:
        out(f"       FAILED: {exc}")
        return 1
    return 0


def remote_mounts_file() -> str:
    from nas_monitor import remote_mounts
    return remote_mounts.CONFIG_FILE


def users_mount_base() -> str:
    from nas_monitor import disk_mutate
    return disk_mutate.MOUNT_BASE


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m nas_monitor.config_backup")
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("restore", help="restore a configuration backup (plan only unless --apply)")
    r.add_argument("archive")
    r.add_argument("--apply", action="store_true", help="actually perform the restore")
    c = sub.add_parser("create", help="write a backup file (same content as the dashboard download)")
    c.add_argument("output")
    args = parser.parse_args(argv)

    if hasattr(os, "geteuid") and os.geteuid() != 0 and (args.cmd == "create" or args.apply):
        print("Run as root (sudo).", file=sys.stderr)
        return 2
    if args.cmd == "create":
        fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(create_archive())
        print(f"Wrote {args.output} (contains secrets - keep it private).")
        return 0
    try:
        return restore(args.archive, apply=args.apply)
    except (OSError, ValueError, tarfile.TarError) as exc:
        print(f"Cannot read backup: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())


def tasks_file() -> str:
    from nas_monitor import scheduler
    return scheduler.CONFIG_FILE
