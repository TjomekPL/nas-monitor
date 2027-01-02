"""
nas_monitor.app
----------------
Flask app, all routes. Every mutating endpoint returns machine-readable
error_code/error_context (and, for soft failures, warning_code/context)
instead of pre-composed prose - see nas_monitor/errors.py. The frontend
(nas_monitor/static/i18n/{pl,en}.js) owns all user-facing text, so this
file and everything it calls never needs to know which language the
dashboard is showing.
"""

from __future__ import annotations

import os
import secrets
from datetime import timedelta

from flask import Flask, Response, g, jsonify, redirect, render_template, request, session, url_for
from flask.sessions import SecureCookieSessionInterface
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from nas_monitor import monitor, users, smb, smb_shares, ssh_keys, network, network_mutate, oplog, auth, system_stats, update_manager, disk_mutate, disk_labels, layout, raid_mutate, system_update, state_store, config_backup, quota, errors, docker_manage, alerts, health_schedule, glances_api, remote_mounts, scheduler, fs_browse, shutdown_setup

# Every account that gets SMB access lands here by default - removable
# afterward like any other group (just uncheck it in the edit form).
# What makes this worth doing at all: general groups can now be granted
# real share access (see smb_shares.py's group_grants), so "everyone
# with SMB access" becomes a genuine one-click group to hand a share to,
# instead of a label nobody ever populates.
DEFAULT_SMB_GROUP = "smb_users"

app = Flask(__name__)
# nginx (see nginx/nas-monitor.conf) is the only thing gunicorn ever
# talks to now - it sits at 127.0.0.1, fronted by nginx doing TLS
# termination. Without this, request.remote_addr would be nginx's own
# address (127.0.0.1) for every single request, which would make the
# fail2ban-facing failed-login log (auth.log_failed_login_attempt) and
# the operations log both useless for telling requests apart by source.
# x_for=1 / x_proto=1: trust exactly one hop of X-Forwarded-* headers -
# there's exactly one proxy (nginx) in front of this app, never more.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
app.secret_key = auth.get_or_create_secret_key()
# Not Strict: Strict would also drop the cookie on a plain top-level link
# click into the dashboard from outside it (e.g. a bookmark opened in a
# new tab counts as "cross-site" to some browsers' Strict handling),
# which would just look like a random extra login prompt for no reason.
# Lax still blocks the case that actually matters here - a cross-site
# POST (the only way any state-changing endpoint in this app is ever
# reached) - since Lax only forwards cookies on top-level GET navigation.
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True


class _SecureWhenHttpsSessionInterface(SecureCookieSessionInterface):
    """The Secure flag is set whenever the request came in over HTTPS (nginx tells us through
    X-Forwarded-Proto). Not forced: the documented fallback without nginx is plain HTTP, where a
    Secure cookie would never come back and nobody could log in."""

    def get_cookie_secure(self, app):
        return request.is_secure


app.session_interface = _SecureWhenHttpsSessionInterface()


@app.before_request
def _csp_nonce():
    g.csp_nonce = secrets.token_urlsafe(16)


@app.context_processor
def _inject_csp_nonce():
    return {"csp_nonce": getattr(g, "csp_nonce", "")}


@app.after_request
def _security_headers(response):
    """Clickjacking, MIME sniffing, referrer leaks and script injection limits for every response."""
    nonce = getattr(g, "csp_nonce", "")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if not request.path.startswith("/glances/"):
        response.headers.setdefault(
            "Content-Security-Policy",
            f"default-src 'self'; script-src 'self' 'nonce-{nonce}'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'")
    if request.path.startswith("/api/") or request.endpoint in ("dashboard", "login"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response
network_mutate.check_and_recover_on_startup()


@app.context_processor
def inject_static_version():
    """Cache-busting wrapper around url_for('static', ...) - appends the
    file's own mtime as a query string, so a browser (or any caching
    layer in between) can never keep serving a stale dashboard.js/
    style.css after a real deploy. The URL itself changes the moment a
    static file's content does - no manual version bump, no relying on
    a user's hard-refresh to actually bypass their cache (a real
    report: an ordinary refresh alone didn't pick up a JS change after
    an update)."""
    def static_url(filename):
        try:
            version = int(os.path.getmtime(os.path.join(app.static_folder, filename)))
        except OSError:
            version = 0
        return url_for("static", filename=filename, v=version)
    return {"static_url": static_url}


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _origin_matches_host(origin: str) -> bool:
    """True when `origin` (an Origin or Referer value) points at the very
    host:port this request was addressed to. Ports are normalised to the
    scheme default, because nginx forwards `Host $host` without the port."""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(origin)
        origin_port = parts.port or _DEFAULT_PORTS.get(parts.scheme)
        origin_host = (parts.hostname or "").lower()
        host_parts = urlsplit(f"//{request.host}")
        host_port = host_parts.port or _DEFAULT_PORTS.get(request.scheme)
        host_host = (host_parts.hostname or "").lower()
    except ValueError:
        return False
    return bool(origin_host) and origin_host == host_host and origin_port == host_port


def _json_body() -> dict:
    """The request's JSON body as a dict. A body that isn't a JSON object
    (a bare number/string/list - never sent by the dashboard itself) counts
    as empty, so every route's own validation answers with a clean error
    instead of a 500 from calling .get() on the wrong type."""
    data = request.get_json(force=True, silent=True)
    return data if isinstance(data, dict) else {}


def _field(data: dict, key: str) -> str:
    """A string field from a request body, stripped. Anything that isn't
    a string (number, list, null, missing) becomes "" so validation
    downstream rejects it normally rather than crashing on .strip()."""
    value = data.get(key)
    return value.strip() if isinstance(value, str) else ""


def _grants(value) -> dict:
    """{name: "rw"|"ro"} access map from a request body; anything that
    isn't a JSON object counts as empty, and non-string names are dropped."""
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in value.items() if isinstance(k, str)}


@app.before_request
def csrf_origin_check():
    """CSRF guard for every state-changing request. The panel runs as
    root, so SameSite=Lax alone is too thin a defence: a browser always
    attaches an Origin header to a cross-site POST, and if it doesn't
    point back at this very host the request is refused. Requests with
    no Origin/Referer at all (curl, scripts) can't be a browser-driven
    CSRF and pass - they still need a valid session."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    if request.headers.get("Sec-Fetch-Site") == "cross-site":
        blocked = True
    else:
        origin = request.headers.get("Origin") or request.headers.get("Referer")
        blocked = bool(origin) and not _origin_matches_host(origin)
    if not blocked:
        return None
    if request.path.startswith("/api/"):
        return jsonify({"success": False, "error_code": "auth.csrf_blocked", "error_context": {}}), 403
    return ("Forbidden", 403)


_LOOPBACK_ADDRS = ("127.0.0.1", "::1")


def _login_gate_closed():
    kind = "auth.credentials_unreadable" if auth.credentials_status() == "unreadable" else "auth.setup_required"
    if request.path.startswith("/api/"):
        return jsonify({"success": False, "error_code": kind, "error_context": {}}), 503
    return Response("The dashboard login is not usable (%s). On the NAS run: sudo /opt/nas-monitor/reset-admin-password.sh\n" % kind,
                    503, mimetype="text/plain")


@app.before_request
def require_login():
    if not auth.auth_enabled():
        return None
    status = auth.credentials_status()
    if status != "ok":
        # Fail closed. "unreadable" (a damaged credentials file) must never switch the login off, and
        # before the first setup the panel is only usable from the NAS itself, never from the network.
        if request.endpoint in ("static", "glances_api_route"):
            return None
        if status == "missing" and (request.remote_addr or "") in _LOOPBACK_ADDRS:
            return None
        if request.endpoint == "login" and request.method == "GET":
            return None
        return _login_gate_closed()
    if request.endpoint in ("login", "static", "glances_api_route"):
        # glances_api_route has its own gate (dedicated nginx listener +
        # enabled switch + optional password) - see glances_api.check_access.
        return None
    if session.get("authenticated") and session.get("epoch", "") == auth.session_epoch():
        return None
    if request.path.startswith("/api/"):
        return jsonify({"success": False, "error_code": "auth.login_required", "error_context": {}}), 401
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("login.html")

    data = _json_body()
    username = _field(data, "username")
    password = data.get("password") or ""

    locked, seconds_remaining = auth.is_locked_out(username)
    if locked:
        oplog.log_event("auth", "login", "failure", params={"username": username, "reason": "locked_out"}, message="auth.locked_out")
        return jsonify({"success": False, "error_code": "auth.locked_out", "error_context": {"seconds": seconds_remaining}}), 429

    if not auth.verify_credentials(username, password):
        auth.record_failed_login(username)
        auth.log_failed_login_attempt(username, request.remote_addr)
        oplog.log_event("auth", "login", "failure", params={"username": username}, message="auth.invalid_credentials")
        return jsonify({"success": False, "error_code": "auth.invalid_credentials", "error_context": {}}), 401

    auth.clear_login_attempts(username)
    session.clear()
    session["authenticated"] = True
    session["username"] = username
    session["epoch"] = auth.session_epoch()
    duration = auth.get_session_duration_minutes()
    if duration is not None:
        session.permanent = True
        app.permanent_session_lifetime = timedelta(minutes=duration)
    else:
        session.permanent = False  # a plain session cookie - gone when the browser closes

    oplog.log_event("auth", "login", "success", params={"username": username})
    return jsonify({"success": True})


@app.route("/logout", methods=["POST"])
def logout():
    username = session.get("username", "")
    session.clear()
    oplog.log_event("auth", "logout", "success", params={"username": username})
    return jsonify({"success": True})


@app.route("/api/auth/status")
def api_auth_status():
    return jsonify(
        {
            "enabled": auth.auth_enabled(),
            "configured": auth.is_configured(),
            "authenticated": bool(session.get("authenticated")),
            "username": auth.get_username(),
            "session_duration_minutes": auth.get_session_duration_minutes(),
            "ui_scale": auth.get_ui_scale(),
        }
    )


@app.route("/api/auth/change-password", methods=["POST"])
def api_auth_change_password():
    data = _json_body()
    current_password = data.get("current_password") or ""
    new_password = data.get("new_password") or ""

    result = auth.change_password(current_password, new_password)
    if not result["success"]:
        oplog.log_event("auth", "change_password", "failure", params={}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400

    oplog.log_event("auth", "change_password", "success", params={})
    session["epoch"] = auth.session_epoch()     # this browser stays signed in, every other session ends
    return jsonify({"success": True})


@app.route("/api/auth/session-duration", methods=["POST"])
def api_auth_session_duration():
    data = _json_body()
    minutes = data.get("minutes")  # null/None = until the browser closes

    result = auth.set_session_duration_minutes(minutes)
    if not result["success"]:
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    return jsonify({"success": True, "session_duration_minutes": result["session_duration_minutes"]})


@app.route("/api/auth/ui-scale", methods=["POST"])
def api_auth_ui_scale():
    data = _json_body()
    scale = data.get("scale")

    result = auth.set_ui_scale(scale)
    if not result["success"]:
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    return jsonify({"success": True, "ui_scale": result["ui_scale"]})


@app.route("/")
def dashboard():
    return render_template("dashboard.html")


SYNC_STATE_FILE = "raid_sync_state.json"


def _track_sync_completion(raid: list[dict]) -> None:
    """Writes a "sync finished" entry to the ops log when an array that
    was syncing on the previous poll no longer is. There is no
    background worker in this app, so this runs off /api/status polling:
    with the panel closed the entry appears on the next visit, stamped
    with the time it was NOTICED, not the exact finish. An array that
    simply vanished (deleted/stopped mid-sync) is not "finished"."""
    try:
        now = {
            a["name"]: a.get("progress_action") or "resync"
            for a in raid
            if a.get("progress_percent") is not None or a.get("progress_waiting")
        }
        previous = state_store.load(SYNC_STATE_FILE, default={}) or {}
        if previous == now:
            return
        present = {a["name"] for a in raid}
        for name, action in previous.items():
            if name not in now and name in present:
                oplog.log_event("raid", "sync_finished", "success", params={"array": name, "action": action})
        state_store.save(SYNC_STATE_FILE, now)
    except Exception:
        # Bookkeeping must never take the dashboard's main data call down.
        pass


@app.route("/api/status")
def api_status():
    status = monitor.get_full_status()
    _track_sync_completion(status.get("raid") or [])
    return jsonify(status)


@app.route("/api/disks/manageable")
def api_disks_manageable():
    return jsonify({"disks": disk_mutate.list_manageable_disks() + disk_mutate.list_manageable_raid_arrays()})


def _persist_raid_config() -> list[dict]:
    """Thin seam over raid_mutate.persist_config() (mdadm.conf +
    initramfs) so tests can stub it out without ever touching the real
    /etc/mdadm/mdadm.conf."""
    return raid_mutate.persist_config()


@app.route("/api/raid/create", methods=["POST"])
def api_raid_create():
    data = _json_body()
    devices = [d.strip() for d in (data.get("devices") or []) if isinstance(d, str) and d.strip()]
    spares = [d.strip() for d in (data.get("spares") or []) if isinstance(d, str) and d.strip()]
    level = str(data.get("level") or "").strip()
    bitmap = bool(data.get("bitmap", False))
    label = _field(data, "label")
    filesystem = _field(data, "filesystem")

    log_params = {"level": level, "devices": ", ".join(devices)}
    if spares:
        log_params["spares"] = ", ".join(spares)

    result = raid_mutate.create_raid_array(devices, level, spares=spares, bitmap=bitmap)
    if not result["success"]:
        oplog.log_event("raid", "create", "failure", params=log_params, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event("raid", "create", "success", params={**log_params, "array": result["name"]})

    warnings = list(_persist_raid_config())
    if label:
        disk_labels.set_label(result["name"], label)

    # Optional last wizard step: put a filesystem on the new array and
    # mount it, so it is immediately usable for shares. The array itself
    # exists either way, so a failure here is a warning, not a failed create.
    mount_point = None
    if filesystem:
        fmt = disk_mutate.format_disk(result["path"], filesystem, label=label, auto_mount=True)
        if fmt["success"]:
            mount_point = fmt.get("mount_point")
            warnings.extend(fmt.get("warnings", []))
            oplog.log_event("disks", "format", "success", params={"device": result["path"], "filesystem": filesystem, "label": label, "mount_point": mount_point})
        else:
            oplog.log_event("disks", "format", "failure", params={"device": result["path"], "filesystem": filesystem}, message=fmt.get("error_code", ""), error_context=fmt.get("error_context"))
            warnings.append({"code": "raid.format_after_create_failed", "context": {"array": result["name"], "reason": fmt.get("error_code", "")}})

    return jsonify({"success": True, "name": result["name"], "path": result["path"], "mount_point": mount_point, "warnings": warnings})


@app.route("/api/raid/<array_name>/detach", methods=["POST"])
def api_raid_detach(array_name):
    data = _json_body()
    device = _field(data, "device")

    result = raid_mutate.detach_member(array_name, device)
    if not result["success"]:
        oplog.log_event("raid", "detach", "failure", params={"array": array_name, "device": device}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event("raid", "detach", "success", params={"array": array_name, "device": device})
    return jsonify({"success": True, "warnings": result.get("warnings", [])})


@app.route("/api/raid/<array_name>/add", methods=["POST"])
def api_raid_add(array_name):
    data = _json_body()
    device = _field(data, "device")

    result = raid_mutate.add_member(array_name, device)
    if not result["success"]:
        oplog.log_event("raid", "add_member", "failure", params={"array": array_name, "device": device}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event("raid", "add_member", "success", params={"array": array_name, "device": device})
    return jsonify({"success": True})


@app.route("/api/raid/<array_name>/delete", methods=["POST"])
def api_raid_delete(array_name):
    data = _json_body()
    delete_blocking_shares = bool(data.get("delete_blocking_shares", False))
    device = f"/dev/{array_name}"

    # Same cascade this endpoint's disk counterpart (api_disk_unmount)
    # already does: an array-backed share blocking the teardown gets
    # deleted on confirmation (Samba definition + access group only,
    # files preserved) rather than a separate manual cleanup step first
    # - the array is about to be destroyed anyway, so there's nothing
    # left for that share to point at either way.
    #
    # Checked against the array's DETERMINISTIC mount path
    # (MOUNT_BASE/<array-name>, its own "serial" surrogate - see
    # disk_mutate's mounting convention) rather than its CURRENT live
    # mount_point. Real report: a share created while an array was
    # mounted survived indefinitely across repeated delete-and-recreate
    # cycles - this used to only look for blocking shares when the
    # array was mounted AT THE MOMENT of deletion; unmounting first
    # (a completely normal sequence) then deleting skipped share
    # cleanup entirely, and a later array reusing the same name would
    # mount right back on top of that still-configured share.
    manageable_by_name = {a["name"]: a for a in disk_mutate.list_manageable_raid_arrays()}
    mount_point = manageable_by_name.get(array_name, {}).get("mount_point")
    deterministic_mount_point = os.path.join(disk_mutate.MOUNT_BASE, array_name)
    deleted_shares = []
    delete_warnings = []
    blocking = _shares_blocking_unmount(deterministic_mount_point)
    if blocking:
        if not delete_blocking_shares:
            oplog.log_event("raid", "delete", "failure", params={"array": array_name}, message="disks.unmount_blocked_by_shares")
            return jsonify({
                "success": False,
                "error_code": "disks.unmount_blocked_by_shares",
                "error_context": {"shares": ", ".join(blocking)},
            }), 400
        for share_name in blocking:
            del_result = smb_shares.delete_share(share_name, delete_files=False)
            if del_result["success"]:
                deleted_shares.append(share_name)
                oplog.log_event("shares", "delete", "success", params={"name": share_name, "reason": "raid_delete"})
                for w in del_result.get("warnings", []):
                    delete_warnings.append(w)
            else:
                oplog.log_event("shares", "delete", "failure", params={"name": share_name, "reason": "raid_delete"}, message=del_result.get("error_code", ""), error_context=del_result.get("error_context"))

    if mount_point:
        unmount_result = disk_mutate.unmount_disk(device)
        if not unmount_result["success"]:
            oplog.log_event("raid", "delete", "failure", params={"array": array_name}, message=unmount_result.get("error_code", ""), error_context=unmount_result.get("error_context"))
            return jsonify({
                "success": False,
                "error_code": unmount_result["error_code"],
                "error_context": unmount_result["error_context"],
            }), 400

    result = raid_mutate.delete_raid_array(array_name)
    if not result["success"]:
        oplog.log_event("raid", "delete", "failure", params={"array": array_name}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400

    for w in result.get("warnings", []):
        delete_warnings.append(w)
    # The array is stopped now, so the rescan drops its ARRAY line from
    # mdadm.conf - otherwise a stale definition would linger there.
    delete_warnings.extend(_persist_raid_config())
    oplog.log_event("raid", "delete", "success", params={"array": array_name, "members": ", ".join(result.get("members", []))})
    return jsonify({"success": True, "deleted_shares": deleted_shares, "warnings": delete_warnings})


@app.route("/api/backup/download")
def api_backup_download():
    """Configuration backup as a .tar.gz download. Built in memory and
    never written to the server's disk. Contains secrets - see
    config_backup's docstring."""
    try:
        data = config_backup.create_archive()
    except Exception as exc:  # a half-readable system must not 500 with a stack trace
        oplog.log_event("backup", "create", "failure", params={}, message="system.io_failed", error_context={"detail": str(exc)})
        return jsonify({"success": False, "error_code": "system.io_failed", "error_context": {"detail": str(exc)}}), 500
    oplog.log_event("backup", "create", "success", params={"size_kib": max(1, len(data) // 1024)})
    return Response(
        data,
        mimetype="application/gzip",
        headers={
            "Content-Disposition": f'attachment; filename="{config_backup.suggested_filename()}"',
            "Cache-Control": "no-store",
        },
    )


@app.route("/api/layout/<section>")
def api_layout_get(section):
    return jsonify({"order": layout.get_order(section)})


@app.route("/api/layout/<section>", methods=["POST"])
def api_layout_set(section):
    data = _json_body()
    order = data.get("order")
    if not isinstance(order, list):
        return jsonify({"success": False, "error_code": "layout.invalid_order", "error_context": {}}), 400
    result = layout.set_order(section, order)
    if not result["success"]:
        return jsonify({"success": False, "error_code": "system.io_failed", "error_context": {"detail": result.get("error") or ""}}), 400
    return jsonify({"success": True})


@app.route("/api/disks/<name>/smart")
def api_disk_smart(name):
    # On-demand only ("Sprawdź stan" button) - unlike the known/mounted
    # disks in /api/status, raw disks aren't worth polling smartctl for
    # continuously since nothing's using them yet.
    known = {d["name"]: d for d in monitor.list_disks()}
    if name not in known:
        return jsonify({"available": False, "error": "not found"}), 404
    smart = monitor.get_smart_health(known[name]["path"])
    smart["health"] = monitor.classify_health(smart)
    return jsonify(smart)


@app.route("/api/raid/<array_name>/smart")
def api_raid_smart(array_name):
    # A RAID array device itself has no S.M.A.R.T. data of its own -
    # smartctl only ever knows about physical disks - so "Sprawdź stan"
    # on an array's row used to just fail with a flat "no SMART data
    # for md0" (his real report). This aggregates SMART for every
    # member disk instead, which is the information actually being
    # asked for when checking an array's health.
    arrays = {a["name"]: a for a in monitor.get_raid_arrays()}
    arr = arrays.get(array_name)
    if arr is None:
        return jsonify({"available": False, "error": "not found"}), 404
    members = []
    for dev in arr.get("devices") or []:
        device_path = dev.get("device")
        if not device_path:
            continue
        smart = monitor.get_smart_health(device_path)
        members.append({
            "name": os.path.basename(device_path),
            "available": smart.get("available", False),
            "temperature_c": smart.get("temperature_c"),
            "health": monitor.classify_health(smart),
            "passed": smart.get("passed"),
            "power_on_hours": smart.get("power_on_hours"),
            "attributes": smart.get("attributes", {}),
        })
    return jsonify({"available": True, "members": members})


@app.route("/api/disks/<name>/format", methods=["POST"])
def api_disk_format(name):
    data = _json_body()
    filesystem = _field(data, "filesystem")
    label = _field(data, "label")
    auto_mount = data.get("auto_mount", True)
    device = f"/dev/{name}"

    result = disk_mutate.format_disk(device, filesystem, label=label, auto_mount=auto_mount)
    if not result["success"]:
        oplog.log_event("disks", "format", "failure", params={"device": device, "filesystem": filesystem}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event(
        "disks", "format", "success",
        params={"device": device, "filesystem": filesystem, "label": label, "mount_point": result.get("mount_point")},
    )
    return jsonify({"success": True, "mount_point": result.get("mount_point"), "warnings": result.get("warnings", [])})


@app.route("/api/disks/<name>/wipe", methods=["POST"])
def api_disk_wipe(name):
    device = f"/dev/{name}"
    result = disk_mutate.wipe_disk(device)
    if not result["success"]:
        oplog.log_event("disks", "wipe", "failure", params={"device": device}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event("disks", "wipe", "success", params={"device": device})
    return jsonify({"success": True})


@app.route("/api/disks/<name>/mount", methods=["POST"])
def api_disk_mount(name):
    data = _json_body()
    label = _field(data, "label")
    device = f"/dev/{name}"
    result = disk_mutate.mount_disk(device, label=label)
    if not result["success"]:
        oplog.log_event("disks", "mount", "failure", params={"device": device}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event("disks", "mount", "success", params={"device": device, "mount_point": result["mount_point"]})
    return jsonify({"success": True, "mount_point": result["mount_point"]})


def _shares_blocking_unmount(mount_point: str) -> list[str]:
    """Names of shares whose path is this exact mount point or lives
    somewhere underneath it - what api_disk_unmount refuses to unmount
    over (or, once confirmed, deletes). A pure lookup (no side effects)
    so it's testable without needing the whole Flask request/response
    cycle around it."""
    shares_result = smb_shares.list_shares()
    return [
        s["name"] for s in shares_result.get("shares", [])
        if s["path"] == mount_point or s["path"].startswith(mount_point + "/")
    ]


@app.route("/api/disks/<name>/unmount", methods=["POST"])
def api_disk_unmount(name):
    device = f"/dev/{name}"
    data = _json_body()
    delete_blocking_shares = bool(data.get("delete_blocking_shares", False))

    # Check for shares depending on this mount point BEFORE unmounting -
    # not something disk_mutate.unmount_disk itself can check (it has
    # no reason to know shares exist, and importing smb_shares there
    # would create a circular import the other way around).
    #
    # His explicit preference (not OMV's separate multi-step gate, and
    # not silently letting a share start pointing at nothing either):
    # warn what's about to be deleted, and on confirmation actually
    # delete the blocking share(s) - Samba definition + access group
    # only, files preserved, same as any other share deletion - THEN
    # unmount, in one action. Without delete_blocking_shares=true this
    # still just refuses with the exact list, so a stale/missing
    # frontend warning (see unmountDisk's own client-side check) can
    # never silently delete something nobody was told about - the
    # server independently re-verifies this every time.
    manageable_by_name = {d["name"]: d for d in disk_mutate.list_manageable_disks()}
    mount_point = manageable_by_name.get(name, {}).get("mount_point")
    deleted_shares = []
    unmount_warnings = []
    if mount_point:
        blocking = _shares_blocking_unmount(mount_point)
        if blocking:
            if not delete_blocking_shares:
                oplog.log_event("disks", "unmount", "failure", params={"device": device}, message="disks.unmount_blocked_by_shares")
                return jsonify({
                    "success": False,
                    "error_code": "disks.unmount_blocked_by_shares",
                    "error_context": {"shares": ", ".join(blocking)},
                }), 400
            for share_name in blocking:
                del_result = smb_shares.delete_share(share_name, delete_files=False)
                if del_result["success"]:
                    deleted_shares.append(share_name)
                    oplog.log_event("shares", "delete", "success", params={"name": share_name, "reason": "disk_unmount"})
                    # e.g. groupdel failing to remove the share's own
                    # access group - forwarded to the client the same
                    # way a normal (non-cascaded) share delete already
                    # does, so this doesn't quietly drop something
                    # worth knowing about just because it happened as
                    # part of an unmount instead of a direct delete.
                    for w in del_result.get("warnings", []):
                        unmount_warnings.append(w)
                else:
                    oplog.log_event("shares", "delete", "failure", params={"name": share_name, "reason": "disk_unmount"}, message=del_result.get("error_code", ""), error_context=del_result.get("error_context"))

    result = disk_mutate.unmount_disk(device)
    if not result["success"]:
        oplog.log_event("disks", "unmount", "failure", params={"device": device}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({
            "success": False,
            "error_code": result["error_code"],
            "error_context": result["error_context"],
            "deleted_shares": deleted_shares,
        }), 400
    oplog.log_event("disks", "unmount", "success", params={"device": device, "deleted_shares": ", ".join(deleted_shares)})
    return jsonify({"success": True, "deleted_shares": deleted_shares, "warnings": unmount_warnings})


@app.route("/api/system-stats")
def api_system_stats():
    # Deliberately not logged to the operations log - this is a
    # read-only poll firing every couple of seconds for the statusbar,
    # not a user-initiated action, and would drown out everything else
    # in the Log tab.
    return jsonify(system_stats.get_live_stats())


@app.route("/api/update/check")
def api_update_check():
    return jsonify(update_manager.check_for_update())


@app.route("/api/update/apply", methods=["POST"])
def api_update_apply():
    result = update_manager.apply_update()
    if not result.get("success"):
        oplog.log_event("update", "apply", "failure", params={}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify(result), 400
    oplog.log_event("update", "apply", "success", params={"version": result.get("version") or "?"})
    return jsonify(result)


@app.route("/api/system-update/check")
def api_system_update_check():
    return jsonify(system_update.check_for_updates())


@app.route("/api/system-update/apply", methods=["POST"])
def api_system_update_apply():
    data = _json_body()
    packages = None
    if "packages" in data:
        raw = data["packages"]
        packages = [p for p in raw if isinstance(p, str)] if isinstance(raw, list) else []
    result = system_update.apply_updates(packages)
    action = "apply" if packages is None else "apply_selected"
    params = {} if packages is None else {"count": len(packages)}
    if not result.get("success"):
        oplog.log_event("system_update", action, "failure", params=params, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify(result), 400
    oplog.log_event("system_update", action, "success", params=params)
    return jsonify(result)


def _offset_arg() -> int:
    try:
        return int(request.args.get("offset", "0"))
    except ValueError:
        return 0


@app.route("/api/system/reboot", methods=["POST"])
def api_system_reboot():
    data = _json_body()
    running = [t["name"] for t in scheduler.list_tasks()["tasks"] if t.get("running")]
    result = system_update.reboot_now(running, force=data.get("force") is True)
    if not result.get("success"):
        oplog.log_event("system", "reboot", "failure", params={}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return _fail_json(result)
    oplog.log_event("system", "reboot", "success", params={})
    return jsonify({"success": True})


@app.route("/api/system-update/progress")
def api_system_update_progress():
    return jsonify(system_update.get_progress(_offset_arg()))


@app.route("/api/update/progress")
def api_update_progress():
    return jsonify(update_manager.get_progress(_offset_arg()))


def _general_groups():
    """Groups a human should ever see/manage directly - excludes the
    <share>_access groups this tool auto-manages from the Udziały
    section. Showing those here would invite exactly the kind of
    accidental un-sharing (or accidental deletion, for the Groups tab)
    that this filter exists to prevent."""
    share_access_groups = {
        s["access_group"] for s in smb_shares.list_shares().get("shares", []) if s.get("access_group")
    }
    return [g for g in users.list_system_groups() if g["name"] not in share_access_groups]


@app.route("/api/users")
def api_users():
    samba = smb.list_samba_users()
    samba_set = set(samba.get("usernames", []))
    # The dedicated sync account (see ssh_keys.SYNC_ACCOUNT_USERNAME) is
    # not a person and has no SMB access - showing it in the general
    # Users list would invite exactly the kind of accidental edit/delete
    # that share-access groups are already filtered out to avoid below.
    system_users = [u for u in users.list_system_users() if u["username"] != ssh_keys.SYNC_ACCOUNT_USERNAME]
    for u in system_users:
        u["has_smb"] = u["username"] in samba_set
        u["smb_disabled"] = smb.get_account_flags(u["username"])["disabled"] if u["has_smb"] else False

    return jsonify(
        {
            "users": system_users,
            "groups": _general_groups(),
            "samba": samba,
        }
    )


@app.route("/api/groups")
def api_groups():
    return jsonify({"groups": _general_groups()})


@app.route("/api/groups/create", methods=["POST"])
def api_groups_create():
    data = _json_body()
    name = _field(data, "name")

    result = users.create_group(name)
    if not result["success"]:
        oplog.log_event("groups", "create", "failure", params={"name": name}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event("groups", "create", "success", params={"name": name})
    return jsonify({"success": True})


@app.route("/api/groups/<name>/delete", methods=["POST"])
def api_groups_delete(name):
    # Same defense-in-depth as the sync account: the Groups tab UI never
    # offers a share's own access group for deletion, but nothing stops
    # a direct API call from naming one - reject that outright rather
    # than pulling access out from under a share.
    share_access_groups = {
        s["access_group"] for s in smb_shares.list_shares().get("shares", []) if s.get("access_group")
    }
    if name in share_access_groups:
        return jsonify({"success": False, "error_code": "groups.is_share_access_group", "error_context": {"group": name}}), 400

    result = users.delete_group(name)
    if not result["success"]:
        oplog.log_event("groups", "delete", "failure", params={"name": name}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    smb_shares.remove_group_from_all_shares(name)
    oplog.log_event("groups", "delete", "success", params={"name": name})
    return jsonify({"success": True})


@app.route("/api/groups/<name>/members", methods=["POST"])
def api_groups_set_members(name):
    # Same guard as delete - this tab must never touch a share's own
    # auto-managed access group, direct API call or not.
    share_access_groups = {
        s["access_group"] for s in smb_shares.list_shares().get("shares", []) if s.get("access_group")
    }
    if name in share_access_groups:
        return jsonify({"success": False, "error_code": "groups.is_share_access_group", "error_context": {"group": name}}), 400

    existing = {g["name"]: g for g in users.list_system_groups()}
    if name not in existing:
        return jsonify({"success": False, "error_code": "users.group_not_found", "error_context": {"group": name}}), 404

    data = _json_body()
    desired = {u.strip() for u in (data.get("usernames") or []) if u.strip()}
    current = set(existing[name]["members"])

    # add_user_to_group/remove_user_from_group each touch exactly one
    # membership without disturbing the rest of that user's groups (see
    # their docstrings) - applying only the actual diff, rather than
    # e.g. removing everyone and re-adding the desired set, means a
    # failure partway through still leaves every untouched membership
    # exactly as it was.
    for username in sorted(desired - current):
        result = users.add_user_to_group(username, name)
        if not result["success"]:
            oplog.log_event("groups", "update_members", "failure", params={"name": name, "username": username}, message=result.get("error_code", ""), error_context=result.get("error_context"))
            return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    for username in sorted(current - desired):
        result = users.remove_user_from_group(username, name)
        if not result["success"]:
            oplog.log_event("groups", "update_members", "failure", params={"name": name, "username": username}, message=result.get("error_code", ""), error_context=result.get("error_context"))
            return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400

    oplog.log_event(
        "groups", "update_members", "success",
        params={"name": name, "added": sorted(desired - current), "removed": sorted(current - desired)},
    )
    return jsonify({"success": True})


@app.route("/api/users/create", methods=["POST"])
def api_users_create():
    data = _json_body()
    username = _field(data, "username")
    password = data.get("password") or ""
    groups = [g.strip() for g in (data.get("groups") or []) if g.strip()]
    if password and DEFAULT_SMB_GROUP not in groups:
        groups.append(DEFAULT_SMB_GROUP)

    user_result = users.create_user(username, groups=groups, shell=None)
    if not user_result["success"]:
        oplog.log_event("users", "create", "failure", params={"username": username}, message=user_result.get("error_code", ""), error_context=user_result.get("error_context"))
        return jsonify(
            {"success": False, "step": "user", "error_code": user_result["error_code"], "error_context": user_result["error_context"]}
        ), 400

    if password:
        smb_result = smb.set_password(user_result["username"], password)
        if not smb_result["success"]:
            oplog.log_event("users", "create", "failure", params={"username": username}, message="smb_password_failed")
            return jsonify(
                {
                    "success": False,
                    "step": "smb",
                    "error_code": smb_result["error_code"],
                    "error_context": smb_result["error_context"],
                    "note_code": "users.create_smb_password_failed",
                }
            ), 400

    oplog.log_event("users", "create", "success", params={"username": username})
    return jsonify({"success": True, "user": user_result})


@app.route("/api/users/<username>/update", methods=["POST"])
def api_users_update(username):
    data = _json_body()
    groups = [g.strip() for g in (data.get("groups") or []) if g.strip()]
    display_name = _field(data, "display_name") or None
    password = data.get("password") or ""  # empty = leave SMB password unchanged

    user_result = users.update_user(
        username,
        groups=groups,
        display_name=display_name,
    )
    if not user_result["success"]:
        oplog.log_event("users", "update", "failure", params={"username": username}, message=user_result.get("error_code", ""), error_context=user_result.get("error_context"))
        return jsonify(
            {"success": False, "step": "user", "error_code": user_result["error_code"], "error_context": user_result["error_context"]}
        ), 400

    if password:
        smb_result = smb.set_password(username, password)
        if not smb_result["success"]:
            oplog.log_event("users", "update", "failure", params={"username": username}, message="smb_password_failed")
            return jsonify(
                {
                    "success": False,
                    "step": "smb",
                    "error_code": smb_result["error_code"],
                    "error_context": smb_result["error_context"],
                    "note_code": "users.update_smb_password_failed",
                }
            ), 400

    oplog.log_event("users", "update", "success", params={"username": username})
    return jsonify({"success": True, "user": user_result})


@app.route("/api/users/<username>/remove-smb", methods=["POST"])
def api_users_remove_smb(username):
    result = smb.remove_user(username)
    if not result["success"]:
        oplog.log_event("users", "remove_smb", "failure", params={"username": username}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event("users", "remove_smb", "success", params={"username": username})
    return jsonify({"success": True})


@app.route("/api/users/<username>/disable", methods=["POST"])
def api_users_disable(username):
    result = smb.disable_account(username)
    if not result["success"]:
        oplog.log_event("users", "disable", "failure", params={"username": username}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event("users", "disable", "success", params={"username": username})
    return jsonify({"success": True})


@app.route("/api/users/<username>/enable", methods=["POST"])
def api_users_enable(username):
    result = smb.enable_account(username)
    if not result["success"]:
        oplog.log_event("users", "enable", "failure", params={"username": username}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event("users", "enable", "success", params={"username": username})
    return jsonify({"success": True})


@app.route("/api/users/<username>/delete", methods=["POST"])
def api_users_delete(username):
    if username == ssh_keys.SYNC_ACCOUNT_USERNAME:
        return jsonify({"success": False, "error_code": "users.not_found", "error_context": {"username": username}}), 400
    data = _json_body()
    remove_home = bool(data.get("remove_home", False))

    # A stale page can offer to delete an account that's already gone -
    # answer that cleanly instead of running the cleanup below against a
    # name that doesn't exist (and crashing on the missing home dir).
    if not users.user_exists(username):
        return jsonify({"success": False, "error_code": "users.not_found", "error_context": {"username": username}}), 404

    # Best-effort side effects, before the account itself is gone:
    # - drop SMB access (less destructive than deleting the account)
    # - remove the local SSH keypair, so it can't be left orphaned under
    #   a now-deleted account's UID
    # - drop them from every managed share's individual permissions, so
    #   a share's config never keeps a stale entry pointing at a
    #   username that no longer exists
    # A pre-existing remote deployment is NOT touched here - revoking it
    # needs that remote host's password, which nobody supplied as part
    # of "delete this user". had_deployments is captured before the
    # local key is gone, purely to decide whether to warn about it.
    had_deployments = bool(ssh_keys.get_deployments(username))
    smb.remove_user(username)
    ssh_keys.delete_key(username)
    ssh_keys.forget_user(username)
    smb_shares.remove_user_from_all_shares(username)

    user_result = users.delete_user(username, remove_home=remove_home)
    if not user_result["success"]:
        oplog.log_event("users", "delete", "failure", params={"username": username}, message=user_result.get("error_code", ""), error_context=user_result.get("error_context"))
        return jsonify(
            {"success": False, "step": "user", "error_code": user_result["error_code"], "error_context": user_result["error_context"]}
        ), 400

    oplog.log_event("users", "delete", "success", params={"username": username})
    response = {"success": True}
    if had_deployments:
        response["note_code"] = "users.delete_remote_keys_remain"
    return jsonify(response)


@app.route("/api/docker/containers")
def api_docker_containers():
    return jsonify(docker_manage.list_containers())


@app.route("/api/docker/containers/<container_id>/<action>", methods=["POST"])
def api_docker_action(container_id, action):
    result = docker_manage.container_action(container_id, action)
    name = _docker_name(container_id)
    if not result["success"]:
        oplog.log_event("docker", action, "failure", params={"name": name}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        status = 404 if result.get("error_code") == "docker.not_found" else 400
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), status
    oplog.log_event("docker", action, "success", params={"name": name})
    return jsonify({"success": True})


@app.route("/api/docker/containers/<container_id>/logs")
def api_docker_logs(container_id):
    result = docker_manage.container_logs(container_id, request.args.get("tail", docker_manage.LOG_TAIL_DEFAULT))
    if not result["success"]:
        status = 404 if result.get("error_code") == "docker.not_found" else 400
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), status
    return jsonify(result)


def _docker_name(container_id: str) -> str:
    """Container name for the operations log (falls back to the id)."""
    for c in docker_manage.list_containers().get("containers", []):
        if container_id.startswith(c["id"]) or c["id"].startswith(container_id[:12]):
            return c["name"] or c["id"]
    return container_id[:12]


# --------------------------------------------------------------------
# Alerts (engine: nas_monitor/alerts.py) and the routine health jobs
# (scrub + smartd: nas_monitor/health_schedule.py)
# --------------------------------------------------------------------

alerts.start_background()


@app.before_request
def _ensure_alert_engine():
    # No-op once the tick thread runs; restarts it in a worker that was
    # forked after import (e.g. if gunicorn is ever run with --preload).
    alerts.start_background()
    return None


def _fail_json(result, status=400):
    return jsonify({"success": False, "error_code": result["error_code"], "error_context": result.get("error_context", {})}), status


# --------------------------------------------------------------------
# Remote mounts: SMB / NFS / SSHFS (nas_monitor/remote_mounts.py)
# --------------------------------------------------------------------


def _remote_mount_shares_blocking(mount_id):
    """Shares that live on (or under) a remote mount - unmounting or
    removing it would leave them pointing at an empty directory."""
    m = remote_mounts.get_mount(mount_id)
    return _shares_blocking_unmount(m["mountpoint"]) if m else []


def _remote_mounts_respond(result, log_action, params):
    if not result["success"]:
        oplog.log_event("remote_mounts", log_action, "failure", params=params, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return _fail_json(result)
    oplog.log_event("remote_mounts", log_action, "success", params=params)
    body = {"success": True}
    for key in ("id", "mounted", "mount_error", "tasks_updated"):
        if key in result:
            body[key] = result[key]
    return jsonify(body)


@app.route("/api/remote-mounts")
def api_remote_mounts():
    return jsonify(remote_mounts.list_mounts())


@app.route("/api/remote-mounts", methods=["POST"])
def api_remote_mounts_create():
    data = _json_body()
    result = remote_mounts.create(data)
    return _remote_mounts_respond(result, "create", {"name": str(data.get("name", ""))[:40]})


@app.route("/api/fs/browse")
def api_fs_browse():
    result = fs_browse.browse(request.args.get("path", "/"))
    if not result["success"]:
        return _fail_json(result)
    return jsonify(result)


@app.route("/api/remote-mounts/discover", methods=["POST"])
def api_remote_mounts_discover():
    """Read-only lookup of the shares/exports on a host (no log entry, the
    request body can carry a password)."""
    result = remote_mounts.discover(_json_body())
    if not result["success"]:
        return _fail_json(result)
    return jsonify(result)


@app.route("/api/remote-mounts/<mount_id>", methods=["PUT"])
def api_remote_mounts_update(mount_id):
    current = remote_mounts.get_mount(mount_id)
    if current is not None and remote_mounts.is_mounted(current):
        blocking = _shares_blocking_unmount(current["mountpoint"])
        if blocking:
            result = errors.fail({"success": False}, "remote_mounts.blocked_by_shares", shares=", ".join(blocking))
            return _remote_mounts_respond(result, "update", {"name": current["name"]})
    result = remote_mounts.update(mount_id, _json_body())
    if result.get("success") and current is not None:
        moved_to = (remote_mounts.get_mount(mount_id) or {}).get("mountpoint")
        if moved_to and moved_to != current["mountpoint"]:
            # the tasks that worked inside the old folder follow the new one
            result["tasks_updated"] = scheduler.rebase_paths(current["mountpoint"], moved_to)
    return _remote_mounts_respond(result, "update", {"name": (current or {}).get("name", "")})


@app.route("/api/remote-mounts/<mount_id>", methods=["DELETE"])
def api_remote_mounts_delete(mount_id):
    current = remote_mounts.get_mount(mount_id)
    blocking = _remote_mount_shares_blocking(mount_id)
    using = [t["name"] for t in scheduler._load() if (t.get("remote") or {}).get("mount_id") == mount_id]
    if blocking:
        result = errors.fail({"success": False}, "remote_mounts.blocked_by_shares", shares=", ".join(blocking))
    elif using:
        result = errors.fail({"success": False}, "remote_mounts.used_by_tasks", tasks=", ".join(using))
    else:
        result = remote_mounts.delete(mount_id)
    return _remote_mounts_respond(result, "delete", {"name": (current or {}).get("name", "")})


@app.route("/api/remote-mounts/<mount_id>/mount", methods=["POST"])
def api_remote_mounts_mount(mount_id):
    current = remote_mounts.get_mount(mount_id)
    return _remote_mounts_respond(remote_mounts.mount(mount_id), "mount", {"name": (current or {}).get("name", "")})


@app.route("/api/remote-mounts/<mount_id>/unmount", methods=["POST"])
def api_remote_mounts_unmount(mount_id):
    current = remote_mounts.get_mount(mount_id)
    blocking = _remote_mount_shares_blocking(mount_id)
    if blocking:
        result = errors.fail({"success": False}, "remote_mounts.blocked_by_shares", shares=", ".join(blocking))
    else:
        result = remote_mounts.unmount(mount_id)
    return _remote_mounts_respond(result, "unmount", {"name": (current or {}).get("name", "")})


# --------------------------------------------------------------------
# Scheduled tasks (nas_monitor/scheduler.py, task_runner.py)
# --------------------------------------------------------------------


def _tasks_respond(result, log_action, name, extra=()):
    params = {"name": name}
    if not result["success"]:
        oplog.log_event("tasks", log_action, "failure", params=params, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return _fail_json(result)
    oplog.log_event("tasks", log_action, "success", params=params)
    body = {"success": True}
    for key in extra:
        if key in result:
            body[key] = result[key]
    return jsonify(body)


def _task_name(task_id):
    task = scheduler.get_task(task_id)
    return task["name"] if task else ""


@app.route("/api/tasks")
def api_tasks():
    data = scheduler.list_tasks()
    data["remote_mounts"] = [
        {"id": m["id"], "name": m["name"], "protocol": m["protocol"], "host": m["host"], "mountpoint": m["mountpoint"],
         "ssh_user": m.get("ssh_user"), "ssh_port": m.get("ssh_port"), "ssh_key_user": m.get("ssh_key_user")}
        for m in remote_mounts.list_mounts(with_usage=False)["mounts"]
    ]
    return jsonify(data)


@app.route("/api/tasks", methods=["POST"])
def api_tasks_create():
    data = _json_body()
    return _tasks_respond(scheduler.create(data), "create", str(data.get("name", ""))[:60], extra=("id",))


@app.route("/api/tasks/<task_id>", methods=["PUT"])
def api_tasks_update(task_id):
    return _tasks_respond(scheduler.update(task_id, _json_body()), "update", _task_name(task_id))


@app.route("/api/tasks/<task_id>", methods=["DELETE"])
def api_tasks_delete(task_id):
    name = _task_name(task_id)
    return _tasks_respond(scheduler.delete(task_id), "delete", name)


@app.route("/api/tasks/<task_id>/enabled", methods=["POST"])
def api_tasks_enabled(task_id):
    enabled = _json_body().get("enabled")
    result = scheduler.set_enabled(task_id, enabled)
    return _tasks_respond(result, "enable" if enabled is True else "disable", _task_name(task_id))


@app.route("/api/tasks/<task_id>/run", methods=["POST"])
def api_tasks_run(task_id):
    return _tasks_respond(scheduler.run_now(task_id), "run", _task_name(task_id))


@app.route("/api/tasks/<task_id>/verify", methods=["POST"])
def api_tasks_verify(task_id):
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    mode = body.get("mode")
    return _tasks_respond(scheduler.verify(task_id, mode, body.get("item")), "repair" if mode == "repair" else "verify", _task_name(task_id))


@app.route("/api/tasks/<task_id>/stop", methods=["POST"])
def api_tasks_stop(task_id):
    return _tasks_respond(scheduler.stop(task_id), "stop", _task_name(task_id))


@app.route("/api/tasks/<task_id>/live")
def api_tasks_live(task_id):
    result = scheduler.live_output(task_id, request.args.get("offset", 0))
    if not result["success"]:
        return _fail_json(result, 404)
    return jsonify(result)


@app.route("/api/tasks/<task_id>/history")
def api_tasks_history(task_id):
    result = scheduler.history(task_id)
    return jsonify(result) if result["success"] else _fail_json(result)


@app.route("/api/tasks/wake", methods=["POST"])
def api_tasks_wake():
    return _tasks_respond(scheduler.wake_test(_json_body().get("mac")), "wake_test", "", extra=("sent",))


# --------------------------------------------------------------------
# Glances-compatible read-only API for Homarr & co. (nas_monitor/glances_api.py)
# --------------------------------------------------------------------


@app.route("/glances/api/<version>/", defaults={"rest": ""})
@app.route("/glances/api/<version>/<path:rest>")
def glances_api_route(version, rest):
    """Only reachable through nginx's dedicated listener (it adds the
    marker header; the normal HTTPS listener strips it). Everything else
    gets a plain 404, exactly as if the route did not exist."""
    # ProxyFix replaced REMOTE_ADDR with the real client; the connection's own
    # peer (nginx, i.e. loopback) is kept in the "orig" dict - not trusting the
    # client-supplied X-Forwarded-For for this decision.
    orig = request.environ.get("werkzeug.proxy_fix.orig") or {}
    peer = orig.get("REMOTE_ADDR") or request.environ.get("REMOTE_ADDR")
    denied = glances_api.check_access(request.headers.get(glances_api.MARKER_HEADER), peer, request.headers.get("Authorization"))
    if denied == 401:
        return Response("Unauthorized", 401, {"WWW-Authenticate": 'Basic realm="nas-monitor"'})
    if denied:
        return Response("Not Found", 404)
    if version != glances_api.API_VERSION:
        return jsonify({"error": "not found"}), 404
    body, status = glances_api.answer(rest)
    response = jsonify(body)
    response.status_code = status
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/glances", methods=["GET"])
def api_glances():
    return jsonify({"success": True, "config": glances_api.public_config()})


@app.route("/api/glances/config", methods=["POST"])
def api_glances_config():
    body = _json_body()
    result = glances_api.save_config(body)
    if not result["success"]:
        oplog.log_event("glances", "config_save", "failure", message=result.get("error_code", ""), error_context=result.get("error_context"))
        return _fail_json(result)
    oplog.log_event("glances", "config_save", "success")
    return jsonify({"success": True, "config": result["config"]})


@app.route("/api/alerts")
def api_alerts():
    return jsonify(alerts.get_overview())


@app.route("/api/alerts/config", methods=["GET", "POST"])
def api_alerts_config():
    if request.method == "GET":
        return jsonify({"success": True, "config": alerts.public_config()})
    result = alerts.save_config(_json_body())
    if not result["success"]:
        oplog.log_event("alerts", "config_save", "failure", message=result.get("error_code", ""), error_context=result.get("error_context"))
        return _fail_json(result)
    oplog.log_event("alerts", "config_save", "success")
    return jsonify({"success": True, "config": result["config"]})


@app.route("/api/alerts/test", methods=["POST"])
def api_alerts_test():
    channel = _json_body().get("channel", "email")
    if channel not in alerts.CHANNELS:
        return _fail_json(errors.fail({"success": False}, "alerts.invalid_value", field="channel"))
    result = alerts.send_test(channel)
    cfg = alerts.load_config()
    if channel == "ntfy":
        # The topic is the only secret of a public ntfy server - keep it out of the log.
        action, params = "test_push", {}
    else:
        action, params = "test_email", {"to": ", ".join(cfg["email"]["to"])}
    if not result["success"]:
        oplog.log_event("alerts", action, "failure", params=params, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return _fail_json(result)
    oplog.log_event("alerts", action, "success", params=params)
    return jsonify({"success": True})


@app.route("/api/alerts/check", methods=["POST"])
def api_alerts_check():
    """Run every check right now (except the slow apt refresh)."""
    alerts.run_tick(force=True)
    return jsonify(alerts.get_overview())


@app.route("/api/alerts/ack", methods=["POST"])
def api_alerts_ack():
    data = _json_body()
    key = _field(data, "key")
    ack = data.get("ack", True)
    if not isinstance(ack, bool):
        ack = True
    result = alerts.set_ack(key, ack)
    action = "ack" if ack else "unack"
    if not result["success"]:
        return _fail_json(result, 404)
    oplog.log_event("alerts", action, "success", params={"alert": key})
    return jsonify({"success": True})


@app.route("/api/alerts/history/clear", methods=["POST"])
def api_alerts_history_clear():
    alerts.clear_history()
    oplog.log_event("alerts", "history_clear", "success")
    return jsonify({"success": True})


@app.route("/api/health-schedule")
def api_health_schedule():
    return jsonify({
        "scrub": health_schedule.scrub_status(alerts.scrub_info()),
        "smartd": health_schedule.smartd_status(),
    })


def _health_result(result, action, params=None):
    if not result["success"]:
        oplog.log_event("health", action, "failure", params=params or {}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return _fail_json(result)
    oplog.log_event("health", action, "success", params=params or {})
    return jsonify({"success": True})


@app.route("/api/health-schedule/scrub/enable", methods=["POST"])
def api_health_scrub_enable():
    return _health_result(health_schedule.enable_scrub_schedule(), "scrub_schedule_enable")


@app.route("/api/health-schedule/scrub/<name>/<action>", methods=["POST"])
def api_health_scrub_control(name, action):
    result = health_schedule.scrub_control(name, action)
    return _health_result(result, "scrub_start" if action == "start" else "scrub_stop", {"array": name})


@app.route("/api/health-schedule/smartd/apply", methods=["POST"])
def api_health_smartd_apply():
    return _health_result(health_schedule.smartd_apply(), "smartd_apply")


@app.route("/api/health-schedule/smartd/restore", methods=["POST"])
def api_health_smartd_restore():
    return _health_result(health_schedule.smartd_restore(), "smartd_restore")


def quota_label(n) -> str:
    """Human size for the operations log ("2.0 TiB")."""
    try:
        value = float(n)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if value < 1024 or unit == "PiB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return "?"


@app.route("/api/shares")
def api_shares():
    data = smb_shares.list_shares()
    # Disk limit (quota) per share. One cache for the whole request: shares
    # on the same filesystem share a single quotaon/repquota lookup.
    cache: dict = {}
    for share in data.get("shares", []):
        path = share.get("path") or ""
        share["quota"] = quota.get_share_quota(path, cache) if path else {"state": "unsupported", "reason": "mount_unknown"}
    return jsonify(data)


@app.route("/api/shares/<name>/quota", methods=["POST"])
def api_shares_quota(name):
    """Set, change or remove (limit_bytes null/0) a share's disk limit."""
    data = _json_body()
    share = next((sh for sh in smb_shares.list_shares().get("shares", []) if sh["name"] == name), None)
    if share is None:
        result = errors.fail({"success": False}, "shares.not_found", name=name)
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 404
    limit = data.get("limit_bytes")
    result = quota.set_share_quota(share.get("path", ""), limit)
    action = "quota_set" if limit else "quota_clear"
    if not result["success"]:
        oplog.log_event("shares", action, "failure", params={"name": name}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event("shares", action, "success", params={"name": name, "limit": quota_label(limit)} if limit else {"name": name})
    return jsonify({"success": True, "limit_bytes": result.get("limit_bytes")})


@app.route("/api/shares/locations")
def api_shares_locations():
    return jsonify({"locations": smb_shares.list_share_locations()})


@app.route("/api/shares/locations/directories")
def api_shares_location_directories():
    path = (request.args.get("path") or "").strip()
    return jsonify(smb_shares.list_recoverable_directories(path))


@app.route("/api/shares/create", methods=["POST"])
def api_shares_create():
    data = _json_body()
    name = _field(data, "name").lower()
    comment = _field(data, "comment")
    base_path = _field(data, "base_path") or None
    display_name = data.get("display_name")
    permissions = {
        u.strip(): level
        for u, level in _grants(data.get("permissions")).items()
        if u.strip() and level in ("rw", "ro")
    }
    group_grants = {
        g.strip(): level
        for g, level in _grants(data.get("group_grants")).items()
        if g.strip() and level in ("rw", "ro")
    }

    result = smb_shares.create_share(
        name, comment=comment, permissions=permissions, group_grants=group_grants,
        base_path=base_path, display_name=display_name,
    )
    if not result["success"]:
        oplog.log_event("shares", "create", "failure", params={"name": name}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event("shares", "create", "success", params={"name": name, "base_path": base_path or smb_shares.BASE_SHARE_PATH})
    return jsonify({"success": True, "share": result})


@app.route("/api/shares/<name>/update", methods=["POST"])
def api_shares_update(name):
    data = _json_body()
    comment = data.get("comment")
    display_name = data.get("display_name")
    raw_permissions = data.get("permissions")
    permissions = None
    if raw_permissions is not None:
        permissions = {
            u.strip(): level for u, level in _grants(raw_permissions).items() if u.strip() and level in ("rw", "ro")
        }
    raw_group_grants = data.get("group_grants")
    group_grants = None
    if raw_group_grants is not None:
        group_grants = {
            g.strip(): level for g, level in _grants(raw_group_grants).items() if g.strip() and level in ("rw", "ro")
        }

    result = smb_shares.update_share(
        name,
        comment=comment,
        permissions=permissions,
        group_grants=group_grants,
        display_name=display_name,
    )
    if not result["success"]:
        oplog.log_event("shares", "update", "failure", params={"name": name}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event("shares", "update", "success", params={"name": name})
    return jsonify({"success": True, "share": result})


@app.route("/api/shares/<name>/delete", methods=["POST"])
def api_shares_delete(name):
    data = _json_body()
    delete_files = bool(data.get("delete_files", False))

    result = smb_shares.delete_share(name, delete_files=delete_files)
    if not result["success"]:
        oplog.log_event("shares", "delete", "failure", params={"name": name}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event("shares", "delete", "success", params={"name": name})
    return jsonify({"success": True, "share": result})


@app.route("/api/ssh-keys")
def api_ssh_keys():
    ensure_result = ssh_keys.ensure_sync_account_exists()
    if not ensure_result["success"]:
        return jsonify({"keys": [], "error_code": ensure_result["error_code"], "error_context": ensure_result["error_context"]})
    return jsonify({"keys": [ssh_keys.get_key_status(ssh_keys.SYNC_ACCOUNT_USERNAME)]})


def _reject_non_sync_account(username):
    """Defense in depth: the frontend only ever calls these routes with
    the dedicated sync account, but nothing stops a direct API call from
    naming any other account - reject that outright rather than quietly
    generating/deploying a key for whatever username was passed."""
    if username != ssh_keys.SYNC_ACCOUNT_USERNAME:
        return jsonify({"success": False, "error_code": "ssh_keys.not_sync_account", "error_context": {}}), 400
    return None


@app.route("/api/ssh-keys/<username>/generate", methods=["POST"])
def api_ssh_keys_generate(username):
    rejected = _reject_non_sync_account(username)
    if rejected:
        return rejected
    result = ssh_keys.generate_key(username)
    if not result["success"]:
        oplog.log_event("certs", "generate", "failure", params={"username": username}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event("certs", "generate", "success", params={"username": username})
    return jsonify({"success": True, "public_key": result["public_key"]})


@app.route("/api/ssh-keys/<username>/deploy", methods=["POST"])
def api_ssh_keys_deploy(username):
    rejected = _reject_non_sync_account(username)
    if rejected:
        return rejected
    data = _json_body()
    remote_host = _field(data, "remote_host")
    remote_user = _field(data, "remote_user")
    remote_password = data.get("remote_password") or ""
    display_name = _field(data, "display_name") or None

    result = ssh_keys.deploy_key_to_remote(username, remote_host, remote_user, remote_password, display_name)
    target = display_name or remote_host
    if not result["success"]:
        oplog.log_event("certs", "deploy", "failure", params={"username": username, "target": target}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event("certs", "deploy", "success", params={"username": username, "target": target})
    return jsonify({"success": True})


@app.route("/api/remote-power/setup", methods=["POST"])
def api_remote_power_setup():
    """Wizard for "shut the remote server down afterwards": key, install, sudo, test.
    The one-time password is used for this request only and is never logged."""
    data = _json_body()
    port = data.get("port", 22)
    password = data.get("password") if isinstance(data.get("password"), str) else ""
    host = _field(data, "host")
    result = shutdown_setup.setup(
        host=host, port=port if isinstance(port, int) and not isinstance(port, bool) else 0,
        user=_field(data, "user"), system=_field(data, "system"),
        command=_field(data, "command") or shutdown_setup.DEFAULT_COMMAND,
        password=password, install_sudo=data.get("install_sudo") is not False)
    if result.get("error_code"):
        return jsonify(result), 400
    oplog.log_event("certs", "shutdown_setup", "success" if result["success"] else "failure", params={"target": host})
    return jsonify(result)


@app.route("/api/ssh-keys/<username>/delete", methods=["POST"])
def api_ssh_keys_delete(username):
    rejected = _reject_non_sync_account(username)
    if rejected:
        return rejected
    result = ssh_keys.delete_key(username)
    if not result["success"]:
        oplog.log_event("certs", "delete", "failure", params={"username": username}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event("certs", "delete", "success", params={"username": username})
    return jsonify({"success": True})


@app.route("/api/ssh-keys/<username>/deployments/remove", methods=["POST"])
def api_ssh_keys_remove_deployment(username):
    rejected = _reject_non_sync_account(username)
    if rejected:
        return rejected
    data = _json_body()
    remote_host = _field(data, "remote_host")
    remote_user = _field(data, "remote_user")
    remote_password = data.get("remote_password") or ""

    result = ssh_keys.remove_deployment(username, remote_host, remote_user, remote_password)
    if not result["success"]:
        oplog.log_event("certs", "remove_deployment", "failure", params={"username": username, "target": remote_host}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event("certs", "remove_deployment", "success", params={"username": username, "target": remote_host})
    return jsonify({"success": True})


@app.route("/api/network")
def api_network():
    status = network.get_status()
    pending = network_mutate.get_pending_change()
    if pending:
        status["pending_change"] = {
            "token": pending["token"],
            "interface": pending["interface"],
            "created_at": pending["created_at"],
        }
    return jsonify(status)


@app.route("/api/network/<iface>/apply", methods=["POST"])
def api_network_apply(iface):
    data = _json_body()
    ip = _field(data, "ip")
    prefixlen = data.get("prefixlen")
    gateway = _field(data, "gateway")
    dns = data.get("dns") or []

    result = network_mutate.request_ip_change(iface, ip, prefixlen, gateway, dns)
    if not result["success"]:
        oplog.log_event("network", "apply", "failure", params={"interface": iface}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400

    oplog.log_event("network", "apply", "success", params={"interface": iface, "ip": ip})
    return jsonify({"success": True, "token": result["token"], "expires_in": result["expires_in"], "new_host": result["new_host"]})


@app.route("/api/network/confirm", methods=["POST"])
def api_network_confirm():
    data = _json_body()
    token = _field(data, "token")

    result = network_mutate.confirm_change(token)
    if not result["success"]:
        oplog.log_event("network", "confirm", "failure", params={}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400

    oplog.log_event("network", "confirm", "success", params={"interface": result.get("interface", "")})
    return jsonify({"success": True})


@app.route("/api/network/hostname", methods=["POST"])
def api_network_set_hostname():
    data = _json_body()
    result = network_mutate.set_hostname(_field(data, "hostname"))
    if not result["success"]:
        oplog.log_event("network", "set_hostname", "failure", params={}, message=result.get("error_code", ""), error_context=result.get("error_context"))
        return jsonify({"success": False, "error_code": result["error_code"], "error_context": result["error_context"]}), 400
    oplog.log_event("network", "set_hostname", "success", params={"hostname": result["hostname"]})
    return jsonify({"success": True, "hostname": result["hostname"], "warnings": result.get("warnings", [])})


@app.route("/api/log")
def api_log():
    since = request.args.get("since") or None
    until = request.args.get("until") or None
    limit_raw = request.args.get("limit")
    limit = int(limit_raw) if limit_raw and limit_raw.isdigit() else None
    return jsonify(
        {
            "events": oplog.list_events(since=since, until=until, limit=limit),
            "max_entries": oplog.get_max_entries(),
        }
    )


@app.route("/api/log/clear", methods=["POST"])
def api_log_clear():
    result = oplog.clear_events()
    if not result["success"]:
        return jsonify({"success": False, "error_code": "system.io_failed", "error_context": {"detail": result.get("error", "")}}), 400
    return jsonify({"success": True})


@app.route("/api/log/settings", methods=["POST"])
def api_log_settings():
    data = _json_body()
    max_entries = data.get("max_entries")
    try:
        max_entries = int(max_entries)
    except (TypeError, ValueError):
        return jsonify({"success": False, "error_code": "log.invalid_max_entries", "error_context": {}}), 400

    result = oplog.set_max_entries(max_entries)
    if not result["success"]:
        return jsonify({"success": False, "error_code": "system.io_failed", "error_context": {"detail": result.get("error", "")}}), 400
    return jsonify({"success": True, "max_entries": result["max_entries"]})


@app.errorhandler(Exception)
def handle_unexpected_error(exc):
    """Last-resort safety net. Without this, any bug that raises before a
    route's own error handling kicks in - or a routing-level mistake like
    a URL variable name that doesn't match the view function's parameter -
    falls through to Werkzeug's default HTML error page. The frontend
    then fails trying to parse that HTML as JSON ("Unexpected token '<'"),
    and - just as importantly - the failure never reaches oplog, since
    the crash happens before the route's own log_event() call is ever
    reached. This handler guarantees every /api/ failure is both valid
    JSON and visible in the operations log, regardless of where in the
    stack it went wrong."""
    if isinstance(exc, HTTPException):
        if request.path.startswith("/api/"):
            return jsonify({"success": False, "error_code": "system.http_error", "error_context": {"status": exc.code}}), exc.code
        return exc

    app.logger.exception("Unhandled error in %s %s", request.method, request.path)
    if request.path.startswith("/api/"):
        oplog.log_event("system", "error", "failure", params={"path": request.path}, message=str(exc))
        return jsonify({"success": False, "error_code": "system.unexpected_error", "error_context": {"detail": str(exc)}}), 500
    raise exc


def main():
    # Dev/manual run only (production goes through gunicorn behind nginx,
    # see nas-monitor.service). Binds to all interfaces so it's reachable
    # on the LAN - login is app-level (auth.py), but this path has no TLS,
    # so only run it on a trusted network.
    app.run(host="0.0.0.0", port=8420)


if __name__ == "__main__":
    main()
