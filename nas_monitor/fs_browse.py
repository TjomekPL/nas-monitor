"""Directory picker backend: lists the sub-directories of a path so the UI
can offer "Browse" instead of making people type paths (rsync source and
destination of scheduled tasks).

Only directory names are ever returned - never file names or contents.
The panel runs as root and is behind a login, but the listing is still kept
to the minimum: only below /srv (where the NAS keeps its disks, shares and
remote mounts), real directories only, no dot-directories, and a cap on
the number of entries."""
from __future__ import annotations

import os
from typing import Any

from nas_monitor import errors, remote_mounts

MAX_ENTRIES = 500
ROOTS = ["/srv"]   # everything the NAS serves or mounts lives here


def _remote_info(path: str) -> dict[str, Any] | None:
    """If `path` is inside a managed remote mount, say which and whether it
    is actually mounted (an unmounted one is just an empty local folder)."""
    best = None
    for m in remote_mounts.list_mounts(with_usage=False).get("mounts", []):
        mp = m["mountpoint"].rstrip("/")
        if (path == mp or path.startswith(mp + "/")) and (best is None or len(mp) > len(best["mountpoint"])):
            best = {"name": m["name"], "mountpoint": mp, "mounted": bool(m.get("mounted"))}
    return best


def allowed_roots() -> list[str]:
    """/srv plus the mount point of any managed remote disk that was set up
    elsewhere before everything moved under /srv."""
    roots = list(ROOTS)
    for m in remote_mounts.list_mounts(with_usage=False).get("mounts", []):
        mp = m["mountpoint"].rstrip("/")
        if not any(mp == r or mp.startswith(r + "/") for r in roots):
            roots.append(mp)
    return roots


def _allowed(path: str, roots: list[str]) -> bool:
    """Inside a root by name AND by real location: a symlink in /srv that
    points at /etc must not turn the picker into a browser of /etc."""
    def within(p: str, r: str) -> bool:
        return p == r or p.startswith(r.rstrip("/") + "/")

    real = os.path.realpath(path)
    return any(within(path, r) and within(real, os.path.realpath(r)) for r in roots)


def browse(raw_path: Any) -> dict[str, Any]:
    result: dict[str, Any] = {"success": False}
    roots = allowed_roots()
    path = raw_path if isinstance(raw_path, str) and raw_path else roots[0]
    if "\x00" in path or not path.startswith("/") or len(path) > 4096:
        return errors.fail(result, "fs.invalid_path")
    path = os.path.normpath(path)
    if path.startswith("//"):
        path = "/" + path.lstrip("/")
    if not _allowed(path, roots):
        return errors.fail(result, "fs.outside_allowed", roots=", ".join(roots))
    if not os.path.exists(path):
        return errors.fail(result, "fs.not_found", path=path)
    if not os.path.isdir(path):
        return errors.fail(result, "fs.not_directory", path=path)
    try:
        dirs = []
        truncated = False
        with os.scandir(path) as it:
            for entry in it:
                name = entry.name
                if name.startswith("."):
                    continue
                try:
                    if not entry.is_dir():
                        continue
                except OSError:
                    continue
                if len(dirs) >= MAX_ENTRIES:
                    truncated = True
                    break
                dirs.append({"name": name, "path": os.path.join(path, name) if path != "/" else "/" + name})
    except PermissionError:
        return errors.fail(result, "fs.permission_denied", path=path)
    except OSError as exc:
        return errors.io_failed(result, exc, path)
    dirs.sort(key=lambda d: d["name"].lower())
    result.update(
        success=True,
        path=path,
        parent=None if path in roots else os.path.dirname(path),
        roots=roots,
        dirs=dirs,
        truncated=truncated,
        remote=_remote_info(path),
    )
    return result
