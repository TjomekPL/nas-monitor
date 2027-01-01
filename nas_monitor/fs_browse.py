"""Directory picker backend: lists the sub-directories of a path so the UI
can offer "Browse" instead of making people type paths (rsync source and
destination of scheduled tasks).

Only directory names are ever returned - never file names or contents.
The panel runs as root and is behind a login, but the listing is still kept
to the minimum: real directories only, no dot-directories, virtual
filesystems hidden at the top level, and a cap on the number of entries."""
from __future__ import annotations

import os
from typing import Any

from nas_monitor import errors, remote_mounts

MAX_ENTRIES = 500
_HIDDEN_AT_ROOT = {"proc", "sys", "dev", "run", "lost+found"}


def _remote_info(path: str) -> dict[str, Any] | None:
    """If `path` is inside a managed remote mount, say which and whether it
    is actually mounted (an unmounted one is just an empty local folder)."""
    best = None
    for m in remote_mounts.list_mounts(with_usage=False).get("mounts", []):
        mp = m["mountpoint"].rstrip("/")
        if (path == mp or path.startswith(mp + "/")) and (best is None or len(mp) > len(best["mountpoint"])):
            best = {"name": m["name"], "mountpoint": mp, "mounted": bool(m.get("mounted"))}
    return best


def browse(raw_path: Any) -> dict[str, Any]:
    result: dict[str, Any] = {"success": False}
    path = raw_path if isinstance(raw_path, str) and raw_path else "/"
    if "\x00" in path or not path.startswith("/") or len(path) > 4096:
        return errors.fail(result, "fs.invalid_path")
    path = os.path.normpath(path)
    if path.startswith("//"):
        path = "/" + path.lstrip("/")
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
                if name.startswith(".") or (path == "/" and name in _HIDDEN_AT_ROOT):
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
        parent=None if path == "/" else os.path.dirname(path),
        dirs=dirs,
        truncated=truncated,
        remote=_remote_info(path),
    )
    return result
