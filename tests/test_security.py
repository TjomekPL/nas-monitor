"""Security regressions: the login gate fails closed, sessions die with the password,
the attempts file stays bounded, response headers, and no unescaped data in innerHTML."""

import os
import re

import pytest

from nas_monitor import auth, state_store

PASSWORD = "Correct-horse-42"


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, "STATE_DIR", str(tmp_path))
    monkeypatch.delenv("AUTH_ENABLED", raising=False)
    from nas_monitor import app as A
    return A.app


def configured(app_env):
    assert auth.set_credentials("admin", PASSWORD)["success"]
    return app_env


def login(client):
    res = client.post("/login", json={"username": "admin", "password": PASSWORD})
    assert res.status_code == 200
    return client


# ---- the gate fails closed ----


def test_damaged_credentials_file_does_not_switch_the_login_off(app_env, tmp_path):
    (tmp_path / auth.CREDENTIALS_FILE).write_text("{ this is not json")
    assert auth.credentials_status() == "unreadable"
    client = app_env.test_client()
    res = client.get("/api/raid")
    assert res.status_code == 503 and res.get_json()["error_code"] == "auth.credentials_unreadable"
    page = client.get("/")
    assert page.status_code == 503 and "reset-admin-password" in page.get_data(as_text=True)
    assert client.get("/login").status_code == 200           # the login page itself stays reachable
    assert client.post("/login", json={"username": "admin", "password": PASSWORD}).status_code == 503


def test_credentials_file_without_a_hash_is_also_unreadable(app_env, tmp_path):
    (tmp_path / auth.CREDENTIALS_FILE).write_text('{"username": "admin"}')
    assert auth.credentials_status() == "unreadable"
    assert app_env.test_client().get("/api/raid").status_code == 503


def test_before_the_first_setup_only_the_nas_itself_gets_in(app_env):
    assert auth.credentials_status() == "missing"
    client = app_env.test_client()
    assert client.get("/api/auth/status", environ_overrides={"REMOTE_ADDR": "127.0.0.1"}).status_code == 200
    remote = client.get("/api/raid", environ_overrides={"REMOTE_ADDR": "192.168.0.77"})
    assert remote.status_code == 503 and remote.get_json()["error_code"] == "auth.setup_required"
    assert client.get("/", environ_overrides={"REMOTE_ADDR": "192.168.0.77"}).status_code == 503


def test_kill_switch_still_works(app_env, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "0")
    assert app_env.test_client().get("/api/auth/status", environ_overrides={"REMOTE_ADDR": "192.168.0.77"}).status_code == 200


def test_configured_panel_requires_a_session(app_env):
    client = configured(app_env).test_client()
    assert client.get("/api/raid").status_code == 401
    login(client)
    assert client.get("/api/auth/status").get_json()["authenticated"] is True


# ---- sessions end with the password ----


def test_password_change_ends_every_other_session(app_env):
    configured(app_env)
    stolen, mine = login(app_env.test_client()), login(app_env.test_client())
    assert stolen.get("/api/auth/status").get_json()["authenticated"] is True
    res = mine.post("/api/auth/change-password", json={"current_password": PASSWORD, "new_password": "Another-pass-77"})
    assert res.status_code == 200
    assert mine.get("/api/auth/status").get_json()["authenticated"] is True          # this browser stays signed in
    assert stolen.get("/api/auth/status").status_code == 401                          # the other one does not
    assert stolen.get("/api/raid").status_code == 401


def test_resetting_the_admin_password_ends_sessions(app_env):
    configured(app_env)
    client = login(app_env.test_client())
    assert auth.set_credentials("admin", "Brand-new-pass-9")["success"]
    assert client.get("/api/raid").status_code == 401


# ---- the attempts file cannot be grown or used to lift a lockout ----


def test_failed_login_bookkeeping_is_bounded(app_env):
    for i in range(auth.MAX_TRACKED_USERNAMES + 150):
        auth.record_failed_login(f"user{i}" + "x" * 500)
    attempts = state_store.load(auth.LOGIN_ATTEMPTS_FILE, default={})
    assert len(attempts) <= auth.MAX_TRACKED_USERNAMES
    assert all(len(k) <= auth.MAX_TRACKED_USERNAME_LENGTH for k in attempts)


def test_a_flood_of_random_names_does_not_lift_a_lockout(app_env):
    for _ in range(auth.MAX_LOGIN_ATTEMPTS):
        auth.record_failed_login("admin")
    assert auth.is_locked_out("admin")[0] is True
    for i in range(auth.MAX_TRACKED_USERNAMES * 2):
        auth.record_failed_login(f"flood{i}")
    assert auth.is_locked_out("admin")[0] is True


# ---- headers ----


def test_security_headers_and_a_matching_csp_nonce(app_env):
    client = login(configured(app_env).test_client())
    page = client.get("/")
    h = page.headers
    assert h["X-Frame-Options"] == "DENY" and h["X-Content-Type-Options"] == "nosniff" and h["Referrer-Policy"] == "same-origin"
    csp = h["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in csp and "object-src 'none'" in csp and "'unsafe-inline'" not in csp.split("style-src")[0]
    nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
    assert f'<script nonce="{nonce}">' in page.get_data(as_text=True)
    assert "no-store" in page.headers["Cache-Control"]
    assert "no-store" in client.get("/api/auth/status").headers["Cache-Control"]
    second = client.get("/").headers["Content-Security-Policy"]
    assert second != csp                                        # a new nonce for every response


def test_every_inline_script_carries_the_nonce(app_env):
    client = app_env.test_client()
    for path in ("/login",):
        body = client.get(path).get_data(as_text=True)
        for tag in re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", body):
            assert "nonce=" in tag


def test_session_cookie_is_secure_over_https_only(app_env):
    configured(app_env)
    body = {"username": "admin", "password": PASSWORD}
    https = app_env.test_client().post("/login", json=body, headers={"X-Forwarded-Proto": "https"})
    cookie = https.headers["Set-Cookie"]
    assert "Secure" in cookie and "HttpOnly" in cookie and "SameSite=Lax" in cookie
    http = app_env.test_client().post("/login", json=body)
    assert "Secure" not in http.headers["Set-Cookie"] and "HttpOnly" in http.headers["Set-Cookie"]


def test_cross_site_post_is_refused(app_env):
    client = login(configured(app_env).test_client())
    res = client.post("/api/auth/ui-scale", json={"scale": "100"}, headers={"Origin": "https://evil.example"})
    assert res.status_code == 403 and res.get_json()["error_code"] == "auth.csrf_blocked"
    res = client.post("/api/auth/ui-scale", json={"scale": "100"}, headers={"Sec-Fetch-Site": "cross-site"})
    assert res.status_code == 403


# ---- ssh host arguments can never look like options ----


@pytest.mark.parametrize("host", ["-oProxyCommand=id", "--help", "-x"])
def test_hosts_cannot_start_with_a_dash(host):
    from nas_monitor import remote_mounts, shutdown_setup
    assert not remote_mounts._HOST_RE.match(host)
    assert not shutdown_setup._HOST_RE.match(host)


# ---- DOM XSS guard: nothing from the system goes unescaped into innerHTML ----

SAFE_PREFIXES = ("t(", "escapeHtml(")
SAFE_EXACT = {"level", "k", "pct", "Math.min(pct, 100)", "text"}          # text: emptyState escapes it itself


def _template_expressions(source):
    found = []
    for m in re.finditer(r"(?:innerHTML\s*\+?=|insertAdjacentHTML\([^,]+,)\s*`", source):
        j = m.end()
        k, depth = j, 0
        while True:
            c = source[k]
            if c == "\\":
                k += 2
                continue
            if c == "`" and depth == 0:
                break
            if c == "$" and source[k + 1] == "{":
                depth += 1
                k += 2
                continue
            if c == "}" and depth > 0:
                depth -= 1
            k += 1
        tpl = source[j:k]
        p = 0
        while True:
            a = tpl.find("${", p)
            if a < 0:
                break
            d, b = 1, a + 2
            while d:
                d += {"{": 1, "}": -1}.get(tpl[b], 0)
                b += 1
            found.append((source.count("\n", 0, j) + 1, tpl[a + 2:b - 1].strip()))
            p = b
    return found


def test_innerhtml_templates_only_interpolate_escaped_values():
    path = os.path.join(os.path.dirname(__file__), "..", "nas_monitor", "static", "dashboard.js")
    source = open(path, encoding="utf-8").read()
    bad = []
    for line, expr in _template_expressions(source):
        if expr.startswith(SAFE_PREFIXES) or expr in SAFE_EXACT:
            continue
        if re.fullmatch(r"(iface\.effective_up \? 'ok' : 'unknown'|formatRate\(data\.\w+\)|addrLines \|\| \"\\u2013\"|maskLines \|\| \"\\u2013\"|dnsLine \|\| \"\\u2013\")", expr):
            continue          # constants / numbers / values escaped where they are built
        if expr.startswith(('d.fstype ? escapeHtml(', "typeLabel ? `(${escapeHtml(")):
            continue
        if expr.startswith('d.transport === "usb" ?') or expr.startswith("label") or expr.startswith("valueHtml"):
            continue
        bad.append((line, expr))
    assert bad == [], f"unescaped interpolation in innerHTML: {bad}"


def test_a_share_comment_cannot_inject_smb_conf_options():
    from nas_monitor import smb_shares
    text = smb_shares._render_managed_shares([{"name": "media", "path": "/srv/x/media", "comment": "hi\n   force user = root\n[global]"}])
    lines = text.splitlines()
    assert not any(l.strip().startswith("force user") for l in lines)
    assert sum(1 for l in lines if l.startswith("[")) == 1
    assert sum(1 for l in lines if l.startswith("   comment = ")) == 1
