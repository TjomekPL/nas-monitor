"""
nas_monitor.ifupdown
-----------------------
Reading and rewriting the `iface <name> inet ...` stanza of one interface
in /etc/network/interfaces (and any file it `source`s), for hosts where
ifupdown - not NetworkManager - manages the network. That is Debian's
default on a server install.

Design rules:
- Only the one `inet` stanza of the one interface is rewritten; every other
  line of every file (other interfaces, comments, `auto`/`allow-hotplug`,
  inet6 stanzas) is kept byte for byte.
- Options we don't manage (bridge-ports, mtu, post-up, dns-search, ...) are
  preserved when the stanza is converted to static.
- The caller keeps a snapshot (original text of every file we touch) so the
  change can be rolled back exactly - network_mutate does that after its
  30 s confirmation window, same as for NetworkManager.
- Nothing here produces user-facing text; failures are error codes.

DNS: ifupdown only honours `dns-nameservers` when resolvconf/openresolv
is installed. On a plain Debian server /etc/resolv.conf is a regular file
nobody manages, so in that case the nameserver lines there are updated too
(and snapshotted like the other files).
"""

from __future__ import annotations

import glob
import os
import re
import tempfile
from typing import Any

from nas_monitor import errors, system_tools

INTERFACES_FILE = "/etc/network/interfaces"
RESOLV_CONF = "/etc/resolv.conf"

# Keywords that start a new top-level stanza in /etc/network/interfaces.
_STANZA_START = re.compile(r"^\s*(iface|auto|allow-[\w-]+|mapping|source|source-directory|no-auto-down|no-scripts)\b")
_IFACE_LINE = re.compile(r"^\s*iface\s+(\S+)\s+(inet6?)\s+(\S+)")

# Options this module owns when it writes a static config.
_MANAGED_OPTIONS = {"address", "netmask", "broadcast", "network", "gateway", "dns-nameservers", "dns-nameserver"}


def _read(path: str) -> str | None:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return None


def _write_atomic(path: str, text: str) -> None:
    """Replace a file without ever leaving it half-written, keeping its
    mode and owner (a networking file must stay readable by ifup)."""
    directory = os.path.dirname(path) or "."
    try:
        st = os.stat(path)
    except OSError:
        st = None
    fd, tmp = tempfile.mkstemp(prefix=".nas-monitor-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if st is not None:
            os.chmod(tmp, st.st_mode & 0o7777)
            try:
                os.chown(tmp, st.st_uid, st.st_gid)
            except OSError:
                pass
        else:
            os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def config_files(main: str | None = None) -> list[str]:
    """The main file plus everything it pulls in with `source` /
    `source-directory`, in the order ifupdown reads them."""
    main = main or INTERFACES_FILE
    files: list[str] = []
    seen: set[str] = set()

    def visit(path: str) -> None:
        if path in seen:
            return
        seen.add(path)
        text = _read(path)
        if text is None:
            return
        files.append(path)
        base = os.path.dirname(path) or "."
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            parts = stripped.split(None, 1)
            if len(parts) != 2:
                continue
            keyword, arg = parts
            if keyword == "source":
                for pattern in arg.split():
                    pattern = pattern if os.path.isabs(pattern) else os.path.join(base, pattern)
                    for match in sorted(glob.glob(pattern)):
                        visit(match)
            elif keyword == "source-directory":
                directory = arg.strip()
                directory = directory if os.path.isabs(directory) else os.path.join(base, directory)
                for match in sorted(glob.glob(os.path.join(directory, "*"))):
                    # ifupdown only reads names made of letters, digits, _ and -
                    if re.fullmatch(r"[A-Za-z0-9_-]+", os.path.basename(match)):
                        visit(match)

    visit(main)
    return files


def _stanza_bounds(lines: list[str], start: int) -> int:
    """Index one past the last line of the stanza starting at `start`,
    excluding trailing blank/comment lines (they belong to whatever comes
    next, and must survive a rewrite untouched)."""
    end = start + 1
    while end < len(lines) and not _STANZA_START.match(lines[end]):
        end += 1
    while end > start + 1 and (not lines[end - 1].strip() or lines[end - 1].strip().startswith("#")):
        end -= 1
    return end


def find_stanza(iface: str, main: str | None = None) -> dict[str, Any] | None:
    """Locate `iface <iface> inet <method>` (IPv4 only). Returns
    {"path", "start", "end", "method", "lines"} or None."""
    for path in config_files(main):
        text = _read(path)
        if text is None:
            continue
        lines = text.splitlines()
        for i, line in enumerate(lines):
            m = _IFACE_LINE.match(line)
            if m and m.group(1) == iface and m.group(2) == "inet":
                end = _stanza_bounds(lines, i)
                return {"path": path, "start": i, "end": end, "method": m.group(3), "lines": lines[i:end]}
    return None


def parse_options(stanza_lines: list[str]) -> list[tuple[str, str]]:
    options = []
    for line in stanza_lines[1:]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split(None, 1)
        options.append((parts[0], parts[1] if len(parts) > 1 else ""))
    return options


def dns_servers(iface: str) -> list[str]:
    """DNS servers configured for this interface in its stanza."""
    stanza = find_stanza(iface)
    if not stanza:
        return []
    servers: list[str] = []
    for key, value in parse_options(stanza["lines"]):
        if key in ("dns-nameservers", "dns-nameserver"):
            servers.extend(value.split())
    return servers


def render_static(stanza_lines: list[str], iface: str, ip: str, prefixlen: int, gateway: str, dns: list[str]) -> list[str]:
    """New stanza lines: static address/gateway/dns first, then every
    option we don't manage, exactly as it was."""
    indent = "    "
    for line in stanza_lines[1:]:
        if line.strip() and not line.strip().startswith("#"):
            indent = line[: len(line) - len(line.lstrip())] or indent
            break
    out = [f"iface {iface} inet static", f"{indent}address {ip}/{int(prefixlen)}", f"{indent}gateway {gateway}"]
    if dns:
        out.append(f"{indent}dns-nameservers {' '.join(dns)}")
    for line in stanza_lines[1:]:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and stripped.split(None, 1)[0] in _MANAGED_OPTIONS:
            continue
        out.append(line)
    return out


def _with_nameservers(text: str, dns: list[str]) -> str:
    kept = [l for l in text.splitlines() if not re.match(r"^\s*nameserver\b", l)]
    kept += [f"nameserver {d}" for d in dns]
    return "\n".join(kept) + "\n"


def resolv_conf_is_plain() -> bool:
    """True when /etc/resolv.conf is a regular file nobody else rewrites
    (no symlink to systemd-resolved/resolvconf, no resolvconf binary)."""
    return (
        os.path.isfile(RESOLV_CONF)
        and not os.path.islink(RESOLV_CONF)
        and system_tools.find_binary("resolvconf") is None
    )


def snapshot(iface: str) -> dict[str, Any] | None:
    """Original text of every file apply_static() might change."""
    stanza = find_stanza(iface)
    if not stanza:
        return None
    files = {stanza["path"]: _read(stanza["path"])}
    if resolv_conf_is_plain():
        files[RESOLV_CONF] = _read(RESOLV_CONF)
    if any(v is None for v in files.values()):
        return None
    return {"files": files}


def _cycle(iface: str, new_files: dict[str, str]) -> dict[str, Any]:
    """ifdown (while the CURRENT config is still on disk, so it removes
    exactly what it added), write the new files, ifup."""
    result: dict[str, Any] = {"success": False}
    ifdown = system_tools.find_binary("ifdown")
    ifup = system_tools.find_binary("ifup")
    if ifdown is None:
        return errors.tool_missing(result, "ifdown (ifupdown)")
    if ifup is None:
        return errors.tool_missing(result, "ifup (ifupdown)")

    # --force: ifdown refuses an interface it has no state for, which is
    # exactly the case after a crash or a manual `ip` change. Its exit
    # code is deliberately ignored - what matters is that ifup succeeds.
    system_tools.run([ifdown, "--force", iface], timeout=60)

    try:
        for path, text in new_files.items():
            _write_atomic(path, text)
    except OSError as exc:
        return errors.fail(result, "system.io_failed", detail=str(exc))

    code, out, err = system_tools.run([ifup, iface], timeout=90)
    if code != 0:
        return errors.command_failed(result, err, out, code, "ifup")
    result["success"] = True
    return result


def apply_static(iface: str, ip: str, prefixlen: int, gateway: str, dns: list[str], snap: dict[str, Any]) -> dict[str, Any]:
    """Convert/refresh the interface's stanza to a static config and
    bring it up. On failure the original files are restored and the
    interface brought up again before returning, so a rejected change
    never leaves the box without its previous network config."""
    result: dict[str, Any] = {"success": False}
    stanza = find_stanza(iface)
    if not stanza:
        return errors.fail(result, "network.ifupdown_iface_not_found", interface=iface)

    path = stanza["path"]
    original = snap["files"][path]
    lines = original.splitlines()
    new_stanza = render_static(stanza["lines"], iface, ip, prefixlen, gateway, dns)
    new_lines = lines[: stanza["start"]] + new_stanza + lines[stanza["end"]:]
    new_files = {path: "\n".join(new_lines) + "\n"}

    if dns and RESOLV_CONF in snap["files"]:
        new_files[RESOLV_CONF] = _with_nameservers(snap["files"][RESOLV_CONF], dns)

    cycle = _cycle(iface, new_files)
    if not cycle["success"]:
        restore(iface, snap)
        return cycle
    result["success"] = True
    return result


def restore(iface: str, snap: dict[str, Any]) -> dict[str, Any]:
    return _cycle(iface, dict(snap["files"]))
