"""
nas_monitor.network
---------------------
Network configuration - detection first (this module), mutation with a
mandatory auto-rollback safety net to follow separately. A bad network
change is the one mistake on this whole tool that can't be fixed by
trying again from the dashboard - the dashboard itself becomes
unreachable - so detection has to be rock solid and mutation has to
default to reverting itself.

Different Debian installs manage networking differently (NetworkManager
on a desktop like a KDE Plasma box, systemd-networkd or plain ifupdown on
a headless server/Pi) - this module detects which one is actually active
rather than assuming, the same way the rest of this project reads real
system state instead of guessing.
"""

from __future__ import annotations

import json
import os
from typing import Any

from nas_monitor import system_tools, errors

HOSTNAME_FILE = "/etc/hostname"


def get_hostname() -> str:
    hostnamectl_path = system_tools.find_binary("hostnamectl")
    if hostnamectl_path:
        code, out, err = system_tools.run([hostnamectl_path, "--static"])
        if code == 0 and out.strip():
            return out.strip()
    if os.path.isfile(HOSTNAME_FILE):
        try:
            with open(HOSTNAME_FILE, "r") as fh:
                content = fh.read().strip()
                if content:
                    return content
        except OSError:
            pass
    return os.uname().nodename


def detect_backend() -> str:
    """Which system actually manages network config here - matters for
    how a future "apply new settings" step would need to work, since
    each backend is configured completely differently.

    NetworkManager and systemd-networkd are checked by whether they're
    actually MANAGING a real interface, not merely whether their
    service happens to be running - a real report: the previous check
    here was `systemctl is-active NetworkManager`, which said yes even
    though NetworkManager wasn't managing his interface at all. Debian
    ships NetworkManager with ifupdown-defined interfaces deliberately
    left "unmanaged" by default (NetworkManager.conf's
    `[ifupdown] managed=false`), specifically so it can coexist
    alongside ifupdown without fighting over the same interface - the
    service can be perfectly healthy and running while genuinely
    managing nothing.
    """
    nmcli_path = system_tools.find_binary("nmcli")
    if nmcli_path:
        code, out, _ = system_tools.run(
            [nmcli_path, "-t", "-f", "DEVICE,STATE,TYPE", "device", "status"], timeout=5
        )
        if code == 0:
            for line in out.splitlines():
                parts = line.split(":")
                if len(parts) < 3:
                    continue
                device, state, dtype = parts[0], parts[1], parts[2]
                if dtype in ("loopback",) or device == "lo":
                    continue
                if state and state != "unmanaged":
                    return "networkmanager"

    networkctl_path = system_tools.find_binary("networkctl")
    if networkctl_path:
        code, out, _ = system_tools.run([networkctl_path, "list", "--no-legend"], timeout=5)
        if code == 0:
            for line in out.splitlines():
                cols = line.split()
                # `networkctl list` columns: IDX LINK TYPE OPERATIONAL SETUP
                if len(cols) < 5:
                    continue
                link_type, setup = cols[2], cols[4]
                if link_type == "loopback":
                    continue
                if setup == "configured":
                    return "systemd-networkd"

    # ifupdown has no daemon to check - a non-trivial /etc/network/interfaces
    # (beyond just the default loopback stanza) is the closest real signal
    if os.path.isfile("/etc/network/interfaces"):
        try:
            with open("/etc/network/interfaces", "r") as fh:
                content = fh.read()
            non_lo_ifaces = [
                line for line in content.splitlines()
                if line.strip().startswith("iface") and "lo" not in line.split()[1:2]
            ]
            if non_lo_ifaces:
                return "ifupdown"
        except OSError:
            pass

    return "unknown"


def _prefixlen_to_netmask(prefixlen: int) -> str:
    mask = (0xFFFFFFFF << (32 - prefixlen)) & 0xFFFFFFFF
    return ".".join(str((mask >> shift) & 0xFF) for shift in (24, 16, 8, 0))


def _classify_interface_type(name: str) -> dict[str, str | None]:
    """Hardware type for the Sieć tab, read from /sys/class/net - not
    guessed from the interface name (which a udev rule could rename to
    anything). Returns {"kind": "wifi"|"ethernet"|"virtual", "bus":
    "usb"|"builtin"|None} - a structured value rather than pre-formatted
    text, since the actual display string ("WiFi (USB)", "Wired (built-
    in)", ...) is language-dependent and composed on the frontend. No
    /device symlink at all means a purely virtual interface (Tailscale,
    Docker, veth, bridges)."""
    base = f"/sys/class/net/{name}"
    device_link = os.path.join(base, "device")
    if not os.path.islink(device_link) and not os.path.isdir(device_link):
        return {"kind": "virtual", "bus": None}

    is_wireless = os.path.isdir(os.path.join(base, "wireless")) or os.path.isdir(os.path.join(base, "phy80211"))

    bus = None
    subsystem_link = os.path.join(device_link, "subsystem")
    try:
        target = os.readlink(subsystem_link)
        bus = os.path.basename(target)
    except OSError:
        pass

    kind = "wifi" if is_wireless else "ethernet"
    if bus == "usb":
        return {"kind": kind, "bus": "usb"}
    if bus in ("pci", "virtio"):
        return {"kind": kind, "bus": "builtin"}
    return {"kind": kind, "bus": None}


def _interface_dns_servers(name: str) -> list[str]:
    """DNS servers actually assigned to this specific connection (from
    DHCP or static config), via NetworkManager - NOT /etc/resolv.conf,
    which reflects the one merged, system-wide "resolver of first
    choice" that systemd-resolved/NetworkManager currently prioritizes
    above every interface. If a VPN/mesh tool like Tailscale is active
    with its own DNS (MagicDNS), that global file shows ITS resolver
    regardless of what's actually configured on this connection - which
    looks like a bug but isn't; it's just a different question. Degrades
    to [] on any backend other than NetworkManager, or if nmcli isn't
    installed - same graceful-empty pattern as everything else here."""
    nmcli_path = system_tools.find_binary("nmcli")
    if nmcli_path is None:
        return _ifupdown_dns_fallback(name)
    code, out, _ = system_tools.run([nmcli_path, "-t", "-f", "IP4.DNS", "device", "show", name])
    if code != 0:
        return _ifupdown_dns_fallback(name)
    servers = []
    for line in out.splitlines():
        if line.startswith("IP4.DNS"):
            _, _, value = line.partition(":")
            if value:
                servers.append(value)
    return servers or _ifupdown_dns_fallback(name)


def _ifupdown_dns_fallback(name: str) -> list[str]:
    """Without NetworkManager managing this interface: the DNS servers its
    /etc/network/interfaces stanza declares (dns-nameservers). Empty when
    it declares none - on a DHCP-configured interface the real ones come
    from the lease and aren't per-interface readable here."""
    try:
        from nas_monitor import ifupdown
        return ifupdown.dns_servers(name)
    except Exception:
        return []


# Interfaces created by container/VM runtimes (Docker, Podman/CNI,
# Kubernetes, LXC/LXD, libvirt). They come and go with every container,
# can't be configured here and would only drown out the real NICs.
# VPN tunnels (tailscale, wg) are deliberately NOT in this list.
_CONTAINER_IFACE_PREFIXES = (
    "docker", "veth", "br-", "virbr", "vnet", "cni", "flannel", "cali",
    "cilium", "lxc", "lxd", "podman", "kube", "weave",
)


def is_container_interface(name: str) -> bool:
    return (name or "").startswith(_CONTAINER_IFACE_PREFIXES)


def list_interfaces() -> dict[str, Any]:
    """Every network interface with its current state, straight from the
    kernel via `ip -j` - true regardless of which backend (if any) is
    managing it. Loopback is excluded, it's never something to configure."""
    result: dict[str, Any] = {"available": False, "interfaces": []}

    ip_path = system_tools.find_binary("ip")
    if ip_path is None:
        return errors.tool_missing(result, "ip (iproute2)")

    code, out, err = system_tools.run([ip_path, "-j", "addr", "show"])
    if code != 0 or not out.strip():
        return errors.command_failed(result, err, out, code, "ip")

    try:
        raw_interfaces = json.loads(out)
    except json.JSONDecodeError:
        return errors.fail(result, "network.parse_failed")

    gateway_by_dev = _default_gateways()

    interfaces = []
    for iface in raw_interfaces:
        name = iface.get("ifname", "")
        if name == "lo" or "LOOPBACK" in (iface.get("flags") or []):
            continue
        if is_container_interface(name):
            continue

        ipv4_addrs = []
        for addr in iface.get("addr_info", []):
            if addr.get("family") != "inet":
                continue
            prefixlen = addr.get("prefixlen", 32)
            ipv4_addrs.append(
                {
                    "address": addr.get("local"),
                    "prefixlen": prefixlen,
                    "netmask": _prefixlen_to_netmask(prefixlen),
                }
            )

        raw_state = iface.get("operstate", "UNKNOWN").lower()
        # Point-to-point/tunnel interfaces (Tailscale, WireGuard, other VPN
        # tools) commonly report operstate "unknown" from the kernel even
        # while genuinely carrying traffic - real carrier-state tracking
        # isn't well supported for that class of virtual device. Treat
        # "unknown" as up if it actually has an address, which for a
        # tunnel interface is a reasonable proxy for "connected".
        effective_up = raw_state == "up" or (raw_state == "unknown" and bool(ipv4_addrs))

        interfaces.append(
            {
                "name": name,
                "mac": iface.get("address"),
                "state": raw_state,
                "effective_up": effective_up,
                "type": _classify_interface_type(name),
                "addresses": ipv4_addrs,
                "gateway": gateway_by_dev.get(name),
                "dns_servers": _interface_dns_servers(name),
            }
        )

    result["available"] = True
    result["interfaces"] = sorted(interfaces, key=lambda i: i["name"])
    return result


def _default_gateways() -> dict[str, str]:
    """{interface_name: gateway_ip} for every default route."""
    ip_path = system_tools.find_binary("ip")
    if ip_path is None:
        return {}
    code, out, err = system_tools.run([ip_path, "-j", "route", "show", "default"])
    if code != 0 or not out.strip():
        return {}
    try:
        routes = json.loads(out)
    except json.JSONDecodeError:
        return {}
    return {r["dev"]: r["gateway"] for r in routes if "dev" in r and "gateway" in r}


def get_status() -> dict[str, Any]:
    """Everything the Sieć tab needs in one call."""
    interfaces_result = list_interfaces()
    return {
        "hostname": get_hostname(),
        "backend": detect_backend(),
        "interfaces": interfaces_result.get("interfaces", []),
        "error_code": interfaces_result.get("error_code"),
        "error_context": interfaces_result.get("error_context"),
    }
