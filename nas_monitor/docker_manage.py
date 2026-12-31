"""
nas_monitor.docker_manage
---------------------------
Minimal Docker integration: list containers, start/stop/restart/pause/
unpause them, read their logs. Deliberately nothing more - creating and
removing containers (images, volumes, env, networks) belongs to compose
or Portainer, not to a NAS status panel.

Talks to the Docker Engine API over its unix socket with the standard
library only: no `docker` CLI needed, no extra dependency. When the
socket isn't there Docker isn't installed (or not running) and the whole
feature reports `available: False` - the UI then hides its tab.

Container ids are only ever accepted as hex (what the Engine itself
hands out); anything else is rejected before it can reach a URL path.
"""

from __future__ import annotations

import http.client
import json
import re
import socket
from typing import Any

from nas_monitor import errors

SOCKET_PATH = "/var/run/docker.sock"
API_TIMEOUT = 10
ACTION_TIMEOUT = 60  # stop waits up to the container's own grace period (10 s default)
LOG_TAIL_DEFAULT = 300
LOG_TAIL_MAX = 2000
LOG_MAX_BYTES = 512 * 1024
ACTIONS = {"start", "stop", "restart", "pause", "unpause"}
_ID_RE = re.compile(r"^[a-f0-9]{12,64}$")


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._path)
        self.sock = sock


def _request(method: str, path: str, timeout: float = API_TIMEOUT) -> tuple[int, bytes]:
    conn = _UnixHTTPConnection(SOCKET_PATH, timeout)
    try:
        conn.request(method, path)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def _unavailable(result: dict[str, Any]) -> dict[str, Any]:
    return errors.fail(result, "docker.unavailable")


def _ports(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Published ports, one entry per public port (the Engine lists IPv4
    and IPv6 bindings separately)."""
    seen: set[tuple[int, str]] = set()
    out = []
    for p in raw or []:
        public = p.get("PublicPort")
        if not public:
            continue
        proto = p.get("Type", "tcp")
        if (public, proto) in seen:
            continue
        seen.add((public, proto))
        out.append({"public": public, "private": p.get("PrivatePort"), "type": proto})
    return sorted(out, key=lambda x: x["public"])


def _shape(c: dict[str, Any]) -> dict[str, Any]:
    names = c.get("Names") or []
    labels = c.get("Labels") or {}
    return {
        "id": (c.get("Id") or "")[:12],
        "name": (names[0] if names else "").lstrip("/"),
        "image": c.get("Image", ""),
        "state": c.get("State", ""),  # running, exited, paused, restarting, created, ...
        "status": c.get("Status", ""),  # "Up 3 hours", "Exited (0) 2 days ago"
        "created": c.get("Created"),
        "project": labels.get("com.docker.compose.project", ""),
        "host_network": (c.get("HostConfig") or {}).get("NetworkMode") == "host",
        "ports": _ports(c.get("Ports") or []),
    }


def is_available() -> bool:
    try:
        status, _ = _request("GET", "/_ping", timeout=3)
        return status == 200
    except (OSError, http.client.HTTPException):
        return False


def list_containers() -> dict[str, Any]:
    try:
        status, body = _request("GET", "/containers/json?all=1")
    except (OSError, http.client.HTTPException):
        return {"available": False, "containers": []}
    if status != 200:
        return {"available": False, "containers": []}
    try:
        raw = json.loads(body or b"[]")
    except ValueError:
        return {"available": False, "containers": []}
    containers = sorted((_shape(c) for c in raw), key=lambda c: (c["project"], c["name"]))
    return {"available": True, "containers": containers}


def container_action(container_id: str, action: str) -> dict[str, Any]:
    result: dict[str, Any] = {"success": False}
    if action not in ACTIONS:
        return errors.fail(result, "docker.invalid_action", action=str(action)[:20])
    if not _ID_RE.match(container_id or ""):
        return errors.fail(result, "docker.invalid_id")
    try:
        status, body = _request("POST", f"/containers/{container_id}/{action}", timeout=ACTION_TIMEOUT)
    except (OSError, http.client.HTTPException):
        return _unavailable(result)
    # 204 done; 304 already in that state (started a running container, ...)
    if status in (204, 304):
        result["success"] = True
        return result
    if status == 404:
        return errors.fail(result, "docker.not_found")
    detail = ""
    try:
        detail = json.loads(body or b"{}").get("message", "")
    except ValueError:
        pass
    return errors.fail(result, "docker.action_failed", action=action, detail=detail[:300])


def _demux(raw: bytes) -> str:
    """Containers without a TTY stream logs as frames: 8-byte header
    (stream type, 3 zero bytes, big-endian length) then the payload.
    A TTY container sends plain text - recognised by the header not
    looking like a header."""
    out = []
    i = 0
    n = len(raw)
    if n < 8 or raw[0] not in (0, 1, 2) or raw[1:4] != b"\x00\x00\x00":
        return raw.decode("utf-8", errors="replace")
    while i + 8 <= n:
        if raw[i] not in (0, 1, 2) or raw[i + 1 : i + 4] != b"\x00\x00\x00":
            out.append(raw[i:].decode("utf-8", errors="replace"))
            break
        length = int.from_bytes(raw[i + 4 : i + 8], "big")
        out.append(raw[i + 8 : i + 8 + length].decode("utf-8", errors="replace"))
        i += 8 + length
    return "".join(out)


def container_logs(container_id: str, tail: Any = LOG_TAIL_DEFAULT) -> dict[str, Any]:
    result: dict[str, Any] = {"success": False}
    if not _ID_RE.match(container_id or ""):
        return errors.fail(result, "docker.invalid_id")
    try:
        tail_n = int(tail)
    except (TypeError, ValueError):
        tail_n = LOG_TAIL_DEFAULT
    tail_n = max(1, min(tail_n, LOG_TAIL_MAX))
    try:
        status, body = _request("GET", f"/containers/{container_id}/logs?stdout=1&stderr=1&tail={tail_n}")
    except (OSError, http.client.HTTPException):
        return _unavailable(result)
    if status == 404:
        return errors.fail(result, "docker.not_found")
    if status != 200:
        return errors.fail(result, "docker.action_failed", action="logs", detail=f"HTTP {status}")
    result["success"] = True
    # truncate the decoded text, never the raw stream: cutting raw bytes
    # could split a frame and turn the rest into garbage
    result["logs"] = _demux(body)[-LOG_MAX_BYTES:]
    return result
