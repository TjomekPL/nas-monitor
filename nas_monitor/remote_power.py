"""
nas_monitor.remote_power
--------------------------
Waking, probing and shutting down another machine - the building blocks of
a scheduled task such as "wake the backup server, wait for it, sync, shut
it down again".

  * Wake-on-LAN: a magic packet (6 x 0xFF + the MAC address 16 times) as a
    UDP broadcast. Sent to the limited broadcast address and to the
    directed broadcast address of every IPv4 interface, because a single
    255.255.255.255 packet leaves through the default route only.
    Works inside the local network segment; it is not routed.
  * Probing: "is it up" = answers ping, or accepts a TCP connection on one
    of the ports the task needs (SMB 445, NFS 2049, SSH).
  * Shutdown: over SSH with the key of an account that already exists on
    this NAS (no passwords). For a non-root user on the remote side this
    needs `sudo -n`; see the README for the one-line sudoers entry.
"""

from __future__ import annotations

import re
import socket
import time
from typing import Any, Callable

from nas_monitor import system_tools

_MAC_RE = re.compile(r"^([0-9A-Fa-f]{2})([:-])(?:[0-9A-Fa-f]{2}\2){4}[0-9A-Fa-f]{2}$")
WOL_PORT = 9
PORT_BY_PROTOCOL = {"smb": 445, "nfs": 2049}
SSH_OPTIONS = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=10"]


def normalize_mac(mac: Any) -> str | None:
    """aa:bb:cc:dd:ee:ff (lower case, colons), or None if it is not a MAC."""
    if not isinstance(mac, str) or not _MAC_RE.match(mac.strip()):
        return None
    return mac.strip().replace("-", ":").lower()


def magic_packet(mac: str) -> bytes:
    raw = bytes.fromhex(mac.replace(":", ""))
    return b"\xff" * 6 + raw * 16


def _broadcast_addresses() -> list[str]:
    addresses = ["255.255.255.255"]
    try:
        import psutil

        for nic, addrs in psutil.net_if_addrs().items():
            if nic == "lo":
                continue
            for a in addrs:
                if a.family == socket.AF_INET and a.broadcast and a.broadcast not in addresses:
                    addresses.append(a.broadcast)
    except Exception:
        pass
    return addresses


def send_wol(mac: str, sock_factory: Callable[[], Any] | None = None) -> int:
    """Send the magic packet; returns how many destinations it went to.
    Raises OSError only if it could not be sent anywhere."""
    packet = magic_packet(mac)
    sent, last_error = 0, None
    for address in _broadcast_addresses():
        sock = sock_factory() if sock_factory else socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.sendto(packet, (address, WOL_PORT))
            sent += 1
        except OSError as exc:
            last_error = exc
        finally:
            sock.close()
    if sent == 0 and last_error is not None:
        raise last_error
    return sent


def tcp_open(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def pings(host: str) -> bool:
    ping = system_tools.find_binary("ping")
    if ping is None:
        return False
    code, _, _ = system_tools.run([ping, "-c", "1", "-W", "2", host], timeout=5)
    return code == 0


def host_up(host: str, ports: list[int]) -> bool:
    """Answers ping, or accepts a connection on any of the ports."""
    return pings(host) or any(tcp_open(host, port) for port in ports)


def services_ready(host: str, ports: list[int]) -> bool:
    """Every required port accepts connections (ping alone is too early:
    a machine answers ping well before its file sharing is up)."""
    return bool(ports) and all(tcp_open(host, port) for port in ports)


def wait_for(check: Callable[[], bool], timeout: float, interval: float = 5.0,
             sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
             each_round: Callable[[], None] | None = None) -> bool:
    """Poll `check` until it is true or `timeout` seconds pass."""
    deadline = clock() + timeout
    while True:
        if check():
            return True
        if clock() >= deadline:
            return False
        if each_round:
            each_round()
        sleep(interval)


def ssh_shutdown(host: str, user: str, port: int, identity_file: str,
                 command: str = "systemctl poweroff") -> tuple[bool, str]:
    """Ask the remote machine to power off. The connection is cut by the
    shutdown itself, so exit code 255 right after the command counts as
    success; the caller confirms by watching the machine go down."""
    ssh = system_tools.find_binary("ssh")
    if ssh is None:
        return False, "ssh: not installed"
    command = command if user == "root" else "sudo -n " + command
    cmd = [ssh, *SSH_OPTIONS, "-i", identity_file, "-p", str(port), f"{user}@{host}", command]
    code, out, err = system_tools.run(cmd, timeout=40)
    text = (err or out or "").strip()
    if code == 0 or (code == 255 and ("closed by remote host" in text.lower() or "connection reset" in text.lower())):
        return True, text
    return False, text or f"ssh exited {code}"
