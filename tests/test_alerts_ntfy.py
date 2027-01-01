"""ntfy push channel: settings, the HTTP publish call, and how the outbox
tracks delivery per channel (e-mail and push independently)."""
from __future__ import annotations

import io
import json
import ssl
import urllib.error

import pytest

from nas_monitor import alerts, state_store

NOW = 1_800_000_000.0
GOOD = {"enabled": True, "server": "https://ntfy.example.org", "topic": "nas-secret123"}


@pytest.fixture(autouse=True)
def fresh_state(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, "STATE_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def client():
    from nas_monitor import app as app_module
    return app_module.app.test_client()


def cond(subject="smbd", severity="critical"):
    return alerts._cond("service_down", subject, severity, {}, confirm=1, level=None)


# --------------------------------------------------------------------------
# settings
# --------------------------------------------------------------------------


def test_default_is_off_and_points_at_the_public_server():
    cfg = alerts.load_config()
    assert cfg["ntfy"] == {"enabled": False, "server": "https://ntfy.sh", "topic": "", "token": ""}


def test_save_and_mask_token():
    r = alerts.save_config({"ntfy": {**GOOD, "token": "tk_abc123"}})
    assert r["success"]
    assert r["config"]["ntfy"]["token_set"] is True and "token" not in r["config"]["ntfy"]
    assert alerts.load_config()["ntfy"]["token"] == "tk_abc123"
    # an empty token field keeps the saved one, clear_token removes it
    alerts.save_config({"ntfy": {"topic": "nas-other"}})
    assert alerts.load_config()["ntfy"]["token"] == "tk_abc123"
    alerts.save_config({"ntfy": {"clear_token": True}})
    assert alerts.load_config()["ntfy"]["token"] == ""


def test_server_is_normalised_and_blank_means_default():
    alerts.save_config({"ntfy": {"server": "https://ntfy.example.org/"}})
    assert alerts.load_config()["ntfy"]["server"] == "https://ntfy.example.org"
    alerts.save_config({"ntfy": {"server": "  "}})
    assert alerts.load_config()["ntfy"]["server"] == "https://ntfy.sh"


@pytest.mark.parametrize("field,value", [
    ("server", "ftp://ntfy.example.org"),
    ("server", "ntfy.example.org"),
    ("server", "https://user:pw@ntfy.example.org"),
    ("server", "https://ntfy.example.org/?x=1"),
    ("topic", "has space"),
    ("topic", "a/b"),
    ("topic", "x" * 65),
    ("token", "bad token"),
    ("enabled", "yes"),
])
def test_invalid_values_are_rejected(field, value):
    r = alerts.save_config({"ntfy": {field: value}})
    assert not r["success"] and r["error_code"] == "alerts.invalid_value"
    assert r["error_context"]["field"] == f"ntfy.{field}"


def test_enabling_without_a_topic_is_refused():
    r = alerts.save_config({"ntfy": {"enabled": True, "topic": ""}})
    assert r["error_code"] == "alerts.ntfy_incomplete" and r["error_context"]["field"] == "topic"


def test_corrupt_stored_values_fall_back_field_by_field():
    state_store.save(alerts.CONFIG_FILE, {"ntfy": {"enabled": True, "server": "javascript:alert(1)", "topic": "a b", "token": 5}})
    cfg = alerts.load_config()["ntfy"]
    assert cfg["enabled"] is True and cfg["server"] == "https://ntfy.sh" and cfg["topic"] == "" and cfg["token"] == ""


# --------------------------------------------------------------------------
# the publish call
# --------------------------------------------------------------------------


class FakeResponse:
    def read(self, n=-1):
        return b"{}"

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def urlopen(monkeypatch):
    calls = []
    behaviour = {"raise": None}

    def fake(request, timeout=None, context=None):
        calls.append({"request": request, "timeout": timeout, "context": context})
        if behaviour["raise"]:
            raise behaviour["raise"]
        return FakeResponse()

    monkeypatch.setattr(alerts.urllib.request, "urlopen", fake)
    fake.calls, fake.behaviour = calls, behaviour
    return fake


def ntfy_cfg(**over):
    cfg = {"enabled": True, "server": "https://ntfy.example.org", "topic": "nas-secret123", "token": ""}
    cfg.update(over)
    return cfg


def test_publish_posts_utf8_json_to_the_server_root(urlopen):
    assert alerts._ntfy_send(ntfy_cfg(), "Tytuł ąę\nx", "Treść ść", 5, ["rotating_light"])["success"]
    call = urlopen.calls[0]
    request = call["request"]
    assert request.full_url == "https://ntfy.example.org" and request.get_method() == "POST"
    body = json.loads(request.data.decode("utf-8"))
    assert body == {"topic": "nas-secret123", "title": "Tytuł ąę x", "message": "Treść ść",
                    "priority": 5, "tags": ["rotating_light"]}
    assert not request.has_header("Authorization")
    assert call["context"].verify_mode == ssl.CERT_REQUIRED and call["context"].check_hostname


def test_token_is_sent_as_bearer(urlopen):
    alerts._ntfy_send(ntfy_cfg(token="tk_abc"), "t", "m")
    assert urlopen.calls[0]["request"].get_header("Authorization") == "Bearer tk_abc"


def test_long_message_is_cut_to_what_ntfy_accepts(urlopen):
    alerts._ntfy_send(ntfy_cfg(), "t" * 1000, "m" * 10000)
    body = json.loads(urlopen.calls[0]["request"].data)
    assert len(body["title"]) <= 250 and len(body["message"]) <= 3500


def http_error(code):
    return urllib.error.HTTPError("https://x", code, "msg", {}, io.BytesIO(b""))


@pytest.mark.parametrize("error,code", [
    (http_error(401), "alerts.ntfy_auth_failed"),
    (http_error(403), "alerts.ntfy_auth_failed"),
    (http_error(500), "alerts.ntfy_rejected"),
    (http_error(429), "alerts.ntfy_rejected"),
    (urllib.error.URLError(ssl.SSLCertVerificationError("bad cert")), "alerts.ntfy_tls_failed"),
    (urllib.error.URLError(ConnectionRefusedError("refused")), "alerts.ntfy_connect_failed"),
    (TimeoutError("timed out"), "alerts.ntfy_connect_failed"),
    (ssl.SSLError("handshake"), "alerts.ntfy_tls_failed"),
])
def test_failures_are_classified(urlopen, error, code):
    urlopen.behaviour["raise"] = error
    result = alerts._ntfy_send(ntfy_cfg(), "t", "m")
    assert not result["success"] and result["error_code"] == code


def test_priority_and_tags_follow_the_worst_announced_entry():
    def entry(event, severity):
        return {"event": event, "severity": severity}
    assert alerts._push_priority_and_tags([entry("raised", "critical"), entry("raised", "warning")]) == (5, ["rotating_light"])
    assert alerts._push_priority_and_tags([entry("raised", "warning")]) == (4, ["warning"])
    assert alerts._push_priority_and_tags([entry("raised", "info")])[0] == 2
    assert alerts._push_priority_and_tags([entry("resolved", "critical")]) == (3, ["white_check_mark"])


# --------------------------------------------------------------------------
# delivery per channel
# --------------------------------------------------------------------------


class Recorder:
    def __init__(self):
        self.mail, self.push = [], []
        self.mail_error = self.push_error = None

    def smtp(self, cfg, subject, body):
        self.mail.append((subject, body))
        return self._result(self.mail_error)

    def ntfy(self, cfg, title, body, priority=3, tags=None):
        self.push.append({"title": title, "body": body, "priority": priority, "tags": tags})
        return self._result(self.push_error)

    @staticmethod
    def _result(error):
        if error:
            return {"success": False, "error_code": error, "error_context": {"detail": "x"}}
        return {"success": True}


@pytest.fixture
def rec(monkeypatch):
    r = Recorder()
    monkeypatch.setattr(alerts, "_smtp_send", r.smtp)
    monkeypatch.setattr(alerts, "_ntfy_send", r.ntfy)
    monkeypatch.setattr(alerts, "_SLOW_CHECK_FNS", {"smart": lambda *a: [], "quota": lambda *a: [], "updates": lambda *a: []})
    monkeypatch.setattr(alerts, "_FAST_CHECKS", {"services": lambda cfg, st, now: [cond()]})
    return r


def enable_email():
    assert alerts.save_config({"email": {"enabled": True, "host": "h", "from": "a@b.c", "to": ["x@y.z"]}})["success"]


def enable_push():
    assert alerts.save_config({"ntfy": GOOD})["success"]


def test_push_only_delivers_and_marks_the_history(rec):
    enable_push()
    alerts.run_tick(now=NOW)
    alerts.run_tick(now=NOW + 60)
    assert rec.mail == [] and len(rec.push) == 1
    assert rec.push[0]["priority"] == 5 and "smbd" in rec.push[0]["body"]
    overview = alerts.get_overview()
    entry = overview["history"][0]
    assert entry["pushed"] is True and entry["emailed"] is None and overview["outbox"] == 0
    assert overview["ntfy_enabled"] is True and overview["email_enabled"] is False


def test_both_channels_get_the_same_alert(rec):
    enable_email()
    enable_push()
    alerts.run_tick(now=NOW)
    alerts.run_tick(now=NOW + 60)
    assert len(rec.mail) == 1 and len(rec.push) == 1
    entry = alerts.get_overview()["history"][0]
    assert entry["emailed"] is True and entry["pushed"] is True


def test_a_failing_channel_does_not_block_or_repeat_the_other(rec):
    enable_email()
    enable_push()
    rec.mail_error = "alerts.smtp_connect_failed"
    alerts.run_tick(now=NOW)
    alerts.run_tick(now=NOW + 60)
    overview = alerts.get_overview()
    assert len(rec.push) == 1 and overview["history"][0]["pushed"] is True
    assert overview["history"][0]["emailed"] is False and overview["outbox"] == 1
    assert overview["send"]["last_error"]["code"] == "alerts.smtp_connect_failed"
    assert overview["send_ntfy"]["last_error"] is None
    rec.mail_error = None
    alerts.run_tick(now=NOW + 60 + alerts.RETRY_SECONDS + 1)
    overview = alerts.get_overview()
    assert len(rec.mail) == 2 and len(rec.push) == 1          # mail retried, push NOT repeated
    assert overview["outbox"] == 0 and overview["history"][0]["emailed"] is True


def test_failed_push_is_retried_after_the_backoff(rec):
    enable_push()
    rec.push_error = "alerts.ntfy_connect_failed"
    alerts.run_tick(now=NOW)
    alerts.run_tick(now=NOW + 60)
    assert alerts.get_overview()["send_ntfy"]["last_error"]["code"] == "alerts.ntfy_connect_failed"
    alerts.run_tick(now=NOW + 120)
    assert len(rec.push) == 1                                   # inside the backoff window
    rec.push_error = None
    alerts.run_tick(now=NOW + 60 + alerts.RETRY_SECONDS + 1)
    overview = alerts.get_overview()
    assert len(rec.push) == 2 and overview["outbox"] == 0 and overview["history"][0]["pushed"] is True


def test_a_channel_enabled_later_does_not_get_old_alerts(rec):
    enable_email()
    rec.mail_error = "alerts.smtp_connect_failed"
    alerts.run_tick(now=NOW)
    alerts.run_tick(now=NOW + 60)                               # queued for e-mail only
    enable_push()
    alerts.run_tick(now=NOW + 120)
    assert rec.push == []


def test_switching_a_channel_off_stops_it_holding_the_queue(rec):
    enable_email()
    enable_push()
    rec.mail_error = "alerts.smtp_connect_failed"
    alerts.run_tick(now=NOW)
    alerts.run_tick(now=NOW + 60)
    alerts.save_config({"email": {"enabled": False}})
    rec.mail_error = None
    alerts.run_tick(now=NOW + 120)
    assert alerts.get_overview()["outbox"] == 0


def test_muted_alert_resolving_sends_nothing_on_either_channel(rec):
    enable_email()
    enable_push()
    alerts.run_tick(now=NOW)
    alerts.run_tick(now=NOW + 60)
    key = alerts.get_overview()["active"][0]["key"]
    alerts.set_ack(key, True)
    alerts._FAST_CHECKS["services"] = lambda cfg, st, now: []
    alerts.run_tick(now=NOW + 120)
    alerts.run_tick(now=NOW + 180)
    assert len(rec.mail) == 1 and len(rec.push) == 1


def test_old_outbox_entries_without_pending_are_still_delivered_by_mail(rec):
    enable_email()
    state = alerts._load_state()
    state["outbox"] = [{"id": 1, "event": "raised", "severity": "critical", "kind": "service_down",
                        "subject": "smbd", "params": {}, "at": NOW}]
    state["history"] = [{"id": 1, "emailed": False}]
    alerts._save_state(state)
    alerts.run_tick(now=NOW + 5)
    assert len(rec.mail) >= 1 and alerts.get_overview()["outbox"] == 0


# --------------------------------------------------------------------------
# test button and routes
# --------------------------------------------------------------------------


def test_send_test_push_needs_a_topic_and_records_success(urlopen):
    assert alerts.send_test("ntfy")["error_code"] == "alerts.ntfy_incomplete"
    enable_push()
    assert alerts.send_test("ntfy") == {"success": True}
    body = json.loads(urlopen.calls[0]["request"].data)
    assert body["topic"] == "nas-secret123" and "push" in body["message"]
    assert alerts.get_overview()["send_ntfy"]["last_success"]


def test_route_test_push_and_bad_channel(client, urlopen):
    client.post("/api/alerts/config", json={"ntfy": GOOD})
    assert client.post("/api/alerts/test", json={"channel": "ntfy"}).get_json() == {"success": True}
    urlopen.behaviour["raise"] = http_error(401)
    r = client.post("/api/alerts/test", json={"channel": "ntfy"})
    assert r.status_code == 400 and r.get_json()["error_code"] == "alerts.ntfy_auth_failed"
    r = client.post("/api/alerts/test", json={"channel": "sms"})
    assert r.status_code == 400 and r.get_json()["error_code"] == "alerts.invalid_value"


def test_route_config_never_returns_the_token(client):
    r = client.post("/api/alerts/config", json={"ntfy": {**GOOD, "token": "tk_supersecret"}})
    assert r.status_code == 200 and "tk_supersecret" not in r.get_data(as_text=True)
    assert "tk_supersecret" not in client.get("/api/alerts/config").get_data(as_text=True)


def test_topic_never_reaches_the_operations_log(client, urlopen, monkeypatch):
    from nas_monitor import app as app_module
    logged = []
    monkeypatch.setattr(app_module.oplog, "log_event", lambda *a, **k: logged.append((a, k)))
    client.post("/api/alerts/config", json={"ntfy": GOOD})
    client.post("/api/alerts/test", json={"channel": "ntfy"})
    assert logged and "nas-secret123" not in repr(logged)
