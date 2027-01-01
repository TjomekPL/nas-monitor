"""
nas_monitor.shutdown_setup
--------------------------
Wizard behind "shut the remote server down after the task": make sure the
sync account has an SSH key, install its PUBLIC half on the remote machine
(with a one-time password), optionally add a narrow sudo rule that allows
only the power-off command, then TEST the whole chain without powering
anything off.

The password is used once: it travels only in an environment variable
(sshpass -e) or on stdin (sudo -S), never in argv, never on disk, never in
the ops log. The remote system decides the defaults and what can be done
automatically:

  omv            Debian based, root login with a key works once enabled
  truenas_scale  admin user + key added in the GUI (the middleware owns
                 authorized_keys and sudoers, so we only test and explain)
  truenas_core   FreeBSD: `shutdown -p now`, same GUI-owned settings
  linux          any other Linux / Unix with SSH
"""

from __future__ import annotations

import re
import shlex
from typing import Any

from nas_monitor import errors, remote_power, ssh_keys, system_tools

DEFAULT_COMMAND = "systemctl poweroff"
SUDOERS_FILE = "nas-monitor-poweroff"

SYSTEMS: dict[str, dict[str, Any]] = {
    "omv":           {"user": "root",  "command": "systemctl poweroff", "auto_sudo": True,  "gui_managed": False},
    "truenas_scale": {"user": "admin", "command": "systemctl poweroff", "auto_sudo": False, "gui_managed": True},
    "truenas_core":  {"user": "root",  "command": "shutdown -p now",    "auto_sudo": False, "gui_managed": True},
    "linux":         {"user": "root",  "command": "systemctl poweroff", "auto_sudo": True,  "gui_managed": False},
}

_USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
_HOST_RE = re.compile(r"^(?!-)[a-zA-Z0-9_.-]{1,255}$")
# program + up to four plain arguments: no shell metacharacters can get through
COMMAND_RE = re.compile(r"^[A-Za-z0-9_./-]+( [A-Za-z0-9_./=-]+){0,4}$")
SETUP_TIMEOUT = 25


def valid_command(command: Any) -> bool:
    return isinstance(command, str) and len(command) <= 120 and bool(COMMAND_RE.match(command))


def remote_command(user: str, command: str) -> str:
    """What is actually run over SSH: plain for root, through passwordless sudo otherwise."""
    return command if user == "root" else "sudo -n " + command


def _step(steps: list[dict[str, Any]], step_id: str, ok: bool | None, detail: str = "") -> bool:
    steps.append({"id": step_id, "ok": ok, "detail": detail[:300]})
    return bool(ok)


def _ssh_base(ssh: str, port: int, user: str, host: str) -> list[str]:
    return [ssh, "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=10", "-p", str(port), f"{user}@{host}"]


def _password_ssh(ssh: str, sshpass: str, port: int, user: str, host: str, script: str, password: str,
                  stdin: str | None = None) -> tuple[int, str, str]:
    """Run a remote script with password authentication (password only in SSHPASS)."""
    base = _ssh_base(ssh, port, user, host)
    cmd = [sshpass, "-e", base[0], "-o", "PubkeyAuthentication=no", *base[1:], script]
    return system_tools.run(cmd, timeout=SETUP_TIMEOUT, input_text=stdin, extra_env={"SSHPASS": password})


def _key_ssh(ssh: str, key: str, port: int, user: str, host: str, script: str) -> tuple[int, str, str]:
    cmd = [ssh, *remote_power.SSH_OPTIONS, "-o", "IdentitiesOnly=yes", "-i", key, "-p", str(port), f"{user}@{host}", script]
    return system_tools.run(cmd, timeout=SETUP_TIMEOUT)


def _install_key_script() -> str:
    # POSIX sh (also FreeBSD): read the public key from stdin, add it once
    return ("umask 077; mkdir -p ~/.ssh; touch ~/.ssh/authorized_keys; "
            "read -r k; grep -qxF \"$k\" ~/.ssh/authorized_keys || printf '%s\\n' \"$k\" >> ~/.ssh/authorized_keys")


def _sudo_script(user: str, command: str) -> str:
    program, _, args = command.partition(" ")
    rule_tail = f" {args}" if args else ""
    body = (
        "set -e; "
        f"bin=$(command -v {shlex.quote(program)}); [ -n \"$bin\" ]; "
        "tmp=$(mktemp); "
        f"printf '%s ALL=(root) NOPASSWD: %s{rule_tail}\\n' {shlex.quote(user)} \"$bin\" > \"$tmp\"; "
        "visudo -cf \"$tmp\" >/dev/null; "
        f"cp \"$tmp\" /etc/sudoers.d/{SUDOERS_FILE}; chmod 0440 /etc/sudoers.d/{SUDOERS_FILE}; rm -f \"$tmp\""
    )
    return "sudo -S -p '' sh -c " + shlex.quote(body)


def setup(host: str, port: int, user: str, system: str, command: str, password: str = "",
          install_sudo: bool = True, key_user: str = ssh_keys.SYNC_ACCOUNT_USERNAME) -> dict[str, Any]:
    """Run the wizard. Never raises; returns {success, steps, public_key, ...}.
    success means: key login works AND the power-off command is allowed."""
    result: dict[str, Any] = {"success": False, "steps": [], "public_key": None, "system": system,
                              "manual": False}
    steps = result["steps"]
    if system not in SYSTEMS:
        return errors.fail(result, "remote_setup.invalid_value", field="system")
    if not _HOST_RE.match(host or ""):
        return errors.fail(result, "remote_setup.invalid_value", field="host")
    if not _USER_RE.match(user or ""):
        return errors.fail(result, "remote_setup.invalid_value", field="user")
    if not isinstance(port, int) or not 1 <= port <= 65535:
        return errors.fail(result, "remote_setup.invalid_value", field="port")
    if not valid_command(command):
        return errors.fail(result, "remote_setup.invalid_value", field="command")
    if key_user != ssh_keys.SYNC_ACCOUNT_USERNAME:
        return errors.fail(result, "ssh_keys.not_sync_account")

    ssh = system_tools.find_binary("ssh")
    if ssh is None:
        return errors.tool_missing(result, "ssh")
    profile = SYSTEMS[system]

    # 1. a key for the sync account
    ssh_keys.ensure_sync_account_exists()
    status = ssh_keys.get_key_status(key_user)
    created = False
    if not status.get("has_key"):
        generated = ssh_keys.generate_key(key_user)
        if not generated["success"]:
            _step(steps, "key", False, str(generated.get("error_context", {}).get("detail", generated.get("error_code", ""))))
            return result
        created = True
        status = ssh_keys.get_key_status(key_user)
    public_key = status.get("public_key") or ""
    result["public_key"] = public_key
    _step(steps, "key", True, "created" if created else "exists")
    key_path = remote_mounts_key(key_user)
    if key_path is None:
        _step(steps, "key", False, "private key missing")
        return result

    # 2. put the public key on the remote machine (needs the one-time password)
    if password:
        sshpass = system_tools.find_binary("sshpass")
        if sshpass is None:
            return errors.tool_missing(result, "sshpass")
        code, out, err = _password_ssh(ssh, sshpass, port, user, host, _install_key_script(), password, stdin=public_key + "\n")
        _step(steps, "deploy", code == 0, (err or out or f"ssh exited {code}").strip() if code != 0 else "")
    else:
        _step(steps, "deploy", None, "no password given")

    # 3. can we log in with the key now?
    code, out, err = _key_ssh(ssh, key_path, port, user, host, "true")
    login_ok = _step(steps, "login", code == 0, (err or out or f"ssh exited {code}").strip() if code != 0 else "")
    if not login_ok:
        result["manual"] = True
        return result

    # 4. is the power-off command allowed? (root: always; others: passwordless sudo)
    full = remote_command(user, command)
    allowed = True
    if user != "root":
        code, out, err = _key_ssh(ssh, key_path, port, user, host, f"sudo -n -l {command}")
        allowed = code == 0
        if not allowed and install_sudo and password and profile["auto_sudo"]:
            sshpass = system_tools.find_binary("sshpass")
            if sshpass is not None:
                code, out, err = _password_ssh(ssh, sshpass, port, user, host, _sudo_script(user, command), password,
                                               stdin=password + "\n")
                _step(steps, "sudo", code == 0, (err or out or f"ssh exited {code}").strip() if code != 0 else "")
                code, out, err = _key_ssh(ssh, key_path, port, user, host, f"sudo -n -l {command}")
                allowed = code == 0
    _step(steps, "permission", allowed, "" if allowed else "sudo asks for a password or forbids the command")
    if not allowed:
        result["manual"] = True
        return result

    result["success"] = True
    result["command"] = command
    result["remote_command"] = full
    return result


def remote_mounts_key(key_user: str) -> str | None:
    from nas_monitor import remote_mounts
    return remote_mounts._ssh_key_path(key_user)
