"""
nas_monitor.system_update
-----------------------------
OS package updates via apt - the system-level counterpart to
update_manager.py's self-update (that one updates nas-monitor itself
via git; this one updates everything else on the box via apt). Same
overall shape on purpose: a cheap "check" that's safe to call often,
and an "apply" that hands off to a detached background process rather
than holding an HTTP request open for however long `apt-get upgrade`
takes.

Deliberately `apt-get upgrade`, never `dist-upgrade`/`full-upgrade`:
upgrade only ever installs newer versions of packages already present,
never removes one to satisfy a dependency change - the safer default
for something running unattended, at the cost of occasionally leaving
a package pinned at its current version until a human runs a
dist-upgrade by hand. Nothing here does that automatically.

Installing a hand-picked subset uses `apt-get install --only-upgrade
<names>`: the same "never adds a package the box doesn't have" rule,
just scoped to the packages the person ticked in the Updates tab.

apt normally drops to the unprivileged `_apt` user for downloads. Where
that is refused (`seteuid 42 failed`, seen on the real NAS) both the
check and the install retry once with `APT::Sandbox::User=root`: apt
then downloads as root - it only prints a harmless notice - instead of
the whole update feature being unusable.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import time
from typing import Any

from nas_monitor import errors, system_tools

LOG_DIR = "/var/log/nas-monitor"
LOG_PATH = f"{LOG_DIR}/system-update.log"
REBOOT_REQUIRED_PATH = "/var/run/reboot-required"
KERNEL_LINK = "/vmlinuz"  # Debian: symlink to the newest installed kernel image
# The finished line carries the exit code: "<DONE_MARKER> (exit=0) ==="
DONE_MARKER = "=== nas-monitor system update finished"
_DONE_RE = re.compile(re.escape(DONE_MARKER) + r" \(exit=(\d+)\) ===")
UPDATE_TIMEOUT = 120  # apt-get update - network call, package-index size varies
UPGRADABLE_TIMEOUT = 30  # local query against the index just refreshed above
RUNNING_STALE_SECONDS = 1800  # a log untouched this long with no marker = dead run
CHUNK_BYTES = 65536
SANDBOX_OFF = "APT::Sandbox::User=root"
# Debian package names: lowercase alnum, + - . and an optional :arch.
_PKG_RE = re.compile(r"^[a-z0-9][a-z0-9+.\-]*(:[a-z0-9\-]+)?$")
_SANDBOX_ERROR_HINTS = ("seteuid", "setresuid", "Failed to set new user ids")


def reboot_required() -> bool:
    """True when the box should be restarted. Ubuntu drops a marker file,
    Debian doesn't - there the telling fact is a newer kernel installed
    than the one running: /vmlinuz is repointed by the kernel package to
    the newest installed image, uname -r is what actually booted."""
    if os.path.isfile(REBOOT_REQUIRED_PATH):
        return True
    try:
        target = os.path.basename(os.readlink(KERNEL_LINK))
    except OSError:
        return False
    if not target.startswith("vmlinuz-"):
        return False
    return target[len("vmlinuz-"):] != os.uname().release


def _sandbox_refused(stderr: str) -> bool:
    return any(hint in stderr for hint in _SANDBOX_ERROR_HINTS)


def _log_state() -> tuple[str, float | None]:
    """(whole log text, mtime) - ("", None) when there's no log yet."""
    try:
        mtime = os.path.getmtime(LOG_PATH)
        with open(LOG_PATH, "r", errors="replace") as fh:
            return fh.read(), mtime
    except OSError:
        return "", None


def is_running() -> bool:
    content, mtime = _log_state()
    if mtime is None or _DONE_RE.search(content):
        return False
    return (time.time() - mtime) < RUNNING_STALE_SECONDS


def _parse_upgradable(out: str) -> list[dict[str, Any]]:
    packages = []
    for line in out.splitlines():
        line = line.strip()
        # "apt list" always opens with a "Listing..." progress line on
        # stdout, never a real package entry - and every genuine entry
        # has the "name/suite version arch [...]" shape, i.e. a slash.
        if not line or line.startswith("Listing") or "/" not in line:
            continue
        name, rest = line.split("/", 1)
        fields = rest.split()
        suite = fields[0] if fields else ""
        m = re.search(r"upgradable from: ([^\]]+)\]", line)
        packages.append(
            {
                "name": name,
                "suite": suite,
                "new_version": fields[1] if len(fields) > 1 else "",
                "arch": fields[2] if len(fields) > 2 else "",
                "old_version": m.group(1).strip() if m else "",
                "security": "security" in suite,
            }
        )
    return packages


def check_for_updates() -> dict[str, Any]:
    """Refreshes the package index, then lists what's upgradable. Every
    failure mode returns available: True/False plus an error_code
    instead of raising - a stale/corrupt apt state on his box is a real
    possibility this needs to survive, not crash the whole tab over.
    While an install is running the index is left alone (apt holds its
    own lock) and the current list is returned with running: True."""
    apt_get_path = system_tools.find_binary("apt-get")
    if apt_get_path is None:
        return {"available": False, "error_code": "system_update.apt_missing"}

    running = is_running()
    if not running:
        update_code, _, update_err = system_tools.run(
            ["/bin/sh", "-c", f"DEBIAN_FRONTEND=noninteractive {apt_get_path} update -qq"], timeout=UPDATE_TIMEOUT
        )
        if update_code != 0 and _sandbox_refused(update_err):
            update_code, _, update_err = system_tools.run(
                ["/bin/sh", "-c", f"DEBIAN_FRONTEND=noninteractive {apt_get_path} -o {SANDBOX_OFF} update -qq"],
                timeout=UPDATE_TIMEOUT,
            )
        if update_code != 0:
            return {
                "available": True,
                "error_code": "system_update.refresh_failed",
                "error_context": {"detail": update_err.strip()[:300]},
            }

    apt_path = system_tools.find_binary("apt") or apt_get_path
    list_code, out, list_err = system_tools.run([apt_path, "list", "--upgradable"], timeout=UPGRADABLE_TIMEOUT)
    if list_code != 0:
        return {
            "available": True,
            "error_code": "system_update.list_failed",
            "error_context": {"detail": list_err.strip()[:300]},
        }

    packages = _parse_upgradable(out)
    return {
        "available": True,
        "count": len(packages),
        "packages": packages,
        "update_available": len(packages) > 0,
        "reboot_required": reboot_required(),
        "running": running,
    }


def apply_updates(packages: list[str] | None = None) -> dict[str, Any]:
    """Kicks off apt-get update + upgrade in a detached background
    process and returns immediately - identical reasoning to
    update_manager.apply_update(): this can take anywhere from
    instant to several minutes depending on what's downloading, and an
    HTTP request has no business staying open for that. Progress is
    polled separately via get_progress(), which reads the same log
    file this writes DONE_MARKER (with the exit code) to when finished.

    packages=None upgrades everything upgradable; a list upgrades only
    those (and whatever they newly depend on)."""
    apt_get_path = system_tools.find_binary("apt-get")
    if apt_get_path is None:
        return {"success": False, "error_code": "system_update.apt_missing"}

    if packages is not None:
        names = [p for p in packages if isinstance(p, str) and p]
        if not names:
            return {"success": False, "error_code": "system_update.no_packages"}
        for name in names:
            if not _PKG_RE.match(name):
                return {
                    "success": False,
                    "error_code": "system_update.invalid_package",
                    "error_context": {"package": name[:80]},
                }
        install = f"install --only-upgrade {' '.join(shlex.quote(n) for n in dict.fromkeys(names))}"
    else:
        install = "upgrade"

    if is_running():
        return {"success": False, "error_code": "system_update.already_running"}

    apt = shlex.quote(apt_get_path)
    script = f"""
export DEBIAN_FRONTEND=noninteractive
OPT=""
rc=0
echo "$ apt-get update"
if ! {apt} update; then
  echo "--- apt could not drop privileges to _apt; retrying with {SANDBOX_OFF}"
  OPT="-o {SANDBOX_OFF}"
  {apt} $OPT update
  rc=$?
fi
if [ "$rc" -eq 0 ]; then
  echo "$ apt-get {install}"
  {apt} $OPT -y -o Dpkg::Options::=--force-confold {install}
  rc=$?
fi
echo "{DONE_MARKER} (exit=$rc) ==="
"""
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        open(LOG_PATH, "w").close()
    except OSError as exc:
        return {"success": False, "error_code": "system.io_failed", "error_context": {"path": LOG_PATH, "detail": str(exc)}}
    _spawn(script)
    return {"success": True}


def _spawn(script: str) -> None:
    """Runs the install script detached, its output appended to LOG_PATH.
    Its own function so the test-suite can stub the one place that
    would otherwise really run apt on the machine running the tests."""
    with open(LOG_PATH, "a") as log:
        subprocess.Popen(
            ["/bin/sh", "-c", script],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )


def read_log(path: str, offset: int = 0) -> dict[str, Any]:
    """Returns the part of `path` after byte `offset` (at most
    CHUNK_BYTES) plus the offset to ask for next - the console in the UI
    appends chunks instead of re-downloading the whole log every
    poll. An offset past the end means the log was truncated by a new
    run: starts again from 0 and says so (reset: True)."""
    try:
        size = os.path.getsize(path)
        reset = offset > size or offset < 0
        if reset:
            offset = 0
        with open(path, "rb") as fh:
            fh.seek(offset)
            raw = fh.read(CHUNK_BYTES)
    except OSError:
        return {"chunk": "", "next_offset": 0, "reset": offset != 0, "exists": False}
    return {
        "chunk": raw.decode("utf-8", errors="replace"),
        "next_offset": offset + len(raw),
        "reset": reset,
        "exists": True,
    }


def get_progress(offset: int = 0) -> dict[str, Any]:
    """Best-effort chunk of the running/just-finished update log, for
    the frontend to poll while apply_updates() runs in the background.
    No log file yet reads the same as "not done" rather than erroring -
    the frontend just keeps polling either way."""
    result = read_log(LOG_PATH, offset)
    content, _ = _log_state()
    match = _DONE_RE.search(content)
    result["done"] = match is not None
    result["exit_code"] = int(match.group(1)) if match else None
    result["running"] = is_running()
    result["reboot_required"] = os.path.isfile(REBOOT_REQUIRED_PATH)
    return result


REBOOT_UNIT = "nas-monitor-reboot"
REBOOT_DELAY_SECONDS = 3


def _schedule_reboot(cmd: list[str]) -> tuple[int, str, str]:
    return system_tools.run(cmd, timeout=15)


def reboot_now(running_tasks: list[str], force: bool = False) -> dict[str, Any]:
    """Restart the machine a few seconds from now (so the HTTP answer still gets out).
    Refused while apt is working (a reboot in the middle of dpkg can break packages) and,
    unless `force`, while scheduled tasks are running (their clean-up would be cut short)."""
    result: dict[str, Any] = {"success": False}
    if is_running():
        return errors.fail(result, "system_update.already_running")
    if running_tasks and not force:
        return errors.fail(result, "system_update.tasks_running", tasks=", ".join(running_tasks))
    systemd_run = system_tools.find_binary("systemd-run")
    systemctl = system_tools.find_binary("systemctl")
    if systemd_run is None or systemctl is None:
        return errors.tool_missing(result, "systemd-run")
    code, out, err = _schedule_reboot([systemd_run, "--quiet", "--collect", f"--unit={REBOOT_UNIT}",
                                       f"--on-active={REBOOT_DELAY_SECONDS}", systemctl, "reboot"])
    if code != 0:
        return errors.fail(result, "system_update.reboot_failed", detail=(err or out).strip()[:300])
    result["success"] = True
    return result
