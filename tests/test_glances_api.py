"""Glances-compatible read-only API for Homarr: settings, the access gate
(marker header from nginx + loopback peer + enabled + optional password),
the routes, and the shape of the data."""
from __future__ import annotations

import base64
import re
from pathlib import Path

import pytest

from nas_monitor import glances_api, state_store

ROOT = Path(__file__).resolve().parent.parent
MARK = {glances_api.MARKER_HEADER: "1"}


@pytest.fixture(autouse=True)
def fresh_state(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, "STATE_DIR", str(tmp_path))
    glances_api.reset_cache()
    return tmp_path


@pytest.fixture
def client():
    from nas_monitor import app as app_module
    return app_module.app.test_client()


def basic(user, password):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


def enable(password=None):
    body = {"enabled": True}
    if password:
        body["password"] = password
    assert glances_api.save_config(body)["success"]


# --------------------------------------------------------------------------
# settings
# --------------------------------------------------------------------------


def test_off_by_default_and_nothing_secret_is_public():
    cfg = glances_api.public_config()
    assert cfg == {"enabled": False, "password_set": False, "port": 61208, "username": "nas"}


def test_password_is_stored_hashed_and_never_returned():
    enable("correct horse")
    raw = state_store.load(glances_api.CONFIG_FILE)
    assert "correct horse" not in str(raw) and raw["password_hash"]
    assert glances_api.public_config()["password_set"] is True
    assert "password_hash" not in glances_api.public_config()


def test_partial_updates_keep_the_rest():
    enable("correct horse")
    glances_api.save_config({"enabled": False})
    assert glances_api.public_config() == {"enabled": False, "password_set": True, "port": 61208, "username": "nas"}
    glances_api.save_config({"password": ""})  # empty = keep
    assert glances_api.public_config()["password_set"] is True


def test_password_can_be_replaced_and_cleared():
    enable("first password")
    before = state_store.load(glances_api.CONFIG_FILE)["password_hash"]
    glances_api.save_config({"password": "second password"})
    assert state_store.load(glances_api.CONFIG_FILE)["password_hash"] != before
    assert glances_api.save_config({"clear_password": True})["config"]["password_set"] is False


@pytest.mark.parametrize("body,code", [
    ({"enabled": "yes"}, "glances.invalid_value"),
    ({"clear_password": "x"}, "glances.invalid_value"),
    ({"password": "short"}, "glances.password_invalid"),
    ({"password": "x" * 129}, "glances.password_invalid"),
    ({"password": "bad\x00password"}, "glances.password_invalid"),
    ({"password": 12345678}, "glances.password_invalid"),
])
def test_invalid_settings_are_rejected(body, code):
    result = glances_api.save_config(body)
    assert result["success"] is False and result["error_code"] == code
    assert glances_api.public_config()["enabled"] is False


# --------------------------------------------------------------------------
# access gate
# --------------------------------------------------------------------------


def test_gate_requires_marker_and_loopback_peer():
    enable()
    assert glances_api.check_access("1", "127.0.0.1", None) is None
    assert glances_api.check_access("1", "::1", None) is None
    assert glances_api.check_access(None, "127.0.0.1", None) == 404
    assert glances_api.check_access("0", "127.0.0.1", None) == 404
    assert glances_api.check_access("1", "192.168.1.50", None) == 404  # direct to gunicorn, not via nginx


def test_gate_is_closed_while_disabled():
    assert glances_api.check_access("1", "127.0.0.1", None) == 404


def test_gate_with_password():
    enable("correct horse")
    assert glances_api.check_access("1", "127.0.0.1", None) == 401
    assert glances_api.check_access("1", "127.0.0.1", "Bearer abc") == 401
    assert glances_api.check_access("1", "127.0.0.1", "Basic !!!not-base64") == 401
    assert glances_api.check_access("1", "127.0.0.1", basic("nas", "wrong")["Authorization"]) == 401
    assert glances_api.check_access("1", "127.0.0.1", basic("root", "correct horse")["Authorization"]) == 401
    assert glances_api.check_access("1", "127.0.0.1", basic("nas", "correct horse")["Authorization"]) is None


def test_password_with_a_colon_works():
    enable("pass:word:1234")
    assert glances_api.check_access("1", "127.0.0.1", basic("nas", "pass:word:1234")["Authorization"]) is None


# --------------------------------------------------------------------------
# routes
# --------------------------------------------------------------------------


def test_route_is_a_plain_404_without_the_marker(client):
    enable()
    assert client.get("/glances/api/4/cpu").status_code == 404


def test_route_serves_with_marker_when_enabled(client):
    enable()
    r = client.get("/glances/api/4/cpu", headers=MARK)
    assert r.status_code == 200 and "total" in r.get_json() and r.headers["Cache-Control"] == "no-store"


def test_route_behind_nginx_real_client_in_forwarded_for(client):
    # what nginx really sends: connection from loopback, real LAN client in X-Forwarded-For
    enable()
    r = client.get("/glances/api/4/status", headers={**MARK, "X-Forwarded-For": "192.168.0.9"},
                   environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert r.status_code == 200


def test_route_refuses_a_direct_lan_connection_even_with_marker_and_forwarded_for(client):
    enable()
    r = client.get("/glances/api/4/status", headers={**MARK, "X-Forwarded-For": "127.0.0.1"},
                   environ_base={"REMOTE_ADDR": "192.168.0.9"})
    assert r.status_code == 404


def test_route_off_means_404_even_with_marker(client):
    assert client.get("/glances/api/4/cpu", headers=MARK).status_code == 404


def test_route_password_challenge(client):
    enable("correct horse")
    r = client.get("/glances/api/4/cpu", headers=MARK)
    assert r.status_code == 401 and "Basic" in r.headers["WWW-Authenticate"]
    ok = client.get("/glances/api/4/cpu", headers={**MARK, **basic("nas", "correct horse")})
    assert ok.status_code == 200


def test_route_ignores_the_panel_login_but_keeps_everything_else_protected(client, monkeypatch):
    from nas_monitor import auth
    monkeypatch.setattr(auth, "auth_enabled", lambda: True)
    monkeypatch.setattr(auth, "credentials_status", lambda: "ok")
    monkeypatch.setattr(auth, "session_epoch", lambda: "")
    enable()
    assert client.get("/glances/api/4/cpu", headers=MARK).status_code == 200
    assert client.get("/api/glances").status_code == 401
    assert client.post("/api/glances/config", json={"enabled": False}).status_code == 401


def test_only_api_version_4_exists(client):
    enable()
    assert client.get("/glances/api/5/version", headers=MARK).status_code == 404
    assert client.get("/glances/api/5/all", headers=MARK).status_code == 404
    assert client.get("/glances/api/3/cpu", headers=MARK).status_code == 404
    assert client.get("/glances/api/4/version", headers=MARK).get_json() == glances_api.EMULATED_VERSION
    assert client.get("/glances/api/4/status", headers=MARK).status_code == 200


def test_read_only(client):
    enable()
    for method in (client.post, client.put, client.delete, client.patch):
        assert method("/glances/api/4/cpu", headers=MARK).status_code == 405


def test_unknown_plugin_and_field_and_deep_path(client):
    enable()
    assert client.get("/glances/api/4/nothing", headers=MARK).status_code == 404
    assert client.get("/glances/api/4/cpu/nofield", headers=MARK).status_code == 404
    assert client.get("/glances/api/4/cpu/total/extra", headers=MARK).status_code == 404
    assert client.get("/glances/api/4/all/cpu", headers=MARK).status_code == 404


def test_field_access_returns_one_field(client):
    enable()
    body = client.get("/glances/api/4/mem/percent", headers=MARK).get_json()
    assert list(body) == ["percent"]


def test_settings_routes_and_log(client):
    from nas_monitor import oplog
    got = client.get("/api/glances").get_json()
    assert got["success"] and got["config"]["enabled"] is False
    r = client.post("/api/glances/config", json={"enabled": True, "password": "hunter2hunter2"})
    assert r.status_code == 200 and "hunter2" not in r.get_data(as_text=True)
    assert "hunter2" not in str(oplog.list_events())
    assert any(e["category"] == "glances" and e["action"] == "config_save" for e in oplog.list_events())
    bad = client.post("/api/glances/config", json={"password": "x"})
    assert bad.status_code == 400 and bad.get_json()["error_code"] == "glances.password_invalid"


# --------------------------------------------------------------------------
# data shapes
# --------------------------------------------------------------------------


def test_pluginslist_matches_what_all_returns():
    body, status = glances_api.answer("pluginslist")
    allp, _ = glances_api.answer("all")
    assert status == 200 and sorted(body) == sorted(allp)


def test_core_plugins_have_the_fields_homarr_reads():
    cpu, _ = glances_api.answer("cpu")
    assert isinstance(cpu["total"], float) and cpu["cpucore"] >= 1
    mem, _ = glances_api.answer("mem")
    assert {"total", "used", "available", "percent"} <= set(mem)
    load, _ = glances_api.answer("load")
    assert {"min1", "min5", "min15", "cpucore"} <= set(load)
    core, _ = glances_api.answer("core")
    assert core["log"] >= core["phys"] >= 1
    assert isinstance(glances_api.answer("percpu")[0], list)
    assert glances_api.answer("sensors")[0] == [] and glances_api.answer("smart")[0] == []
    system, _ = glances_api.answer("system")
    assert system["hostname"] and system["os_name"] == "Linux"


@pytest.mark.parametrize("seconds,text", [
    (59, "0:00:59"), (3723, "1:02:03"), (86400 + 3723, "1 day, 1:02:03"), (5 * 86400 + 60, "5 days, 0:01:00"),
])
def test_uptime_is_printed_like_glances(seconds, text):
    assert glances_api._uptime_string(seconds) == text
    body, _ = glances_api.answer("uptime")
    assert re.fullmatch(r"(\d+ days?, )?\d+:\d\d:\d\d", body)


def fake_partition(device, mount, fstype="ext4"):
    from collections import namedtuple
    return namedtuple("P", "device mountpoint fstype opts")(device, mount, fstype, "rw")


def fake_usage(total=1000, used=250):
    from collections import namedtuple
    return namedtuple("U", "total used free percent")(total, used, total - used, used * 100 / total)


def test_fs_lists_real_disks_once_each(monkeypatch):
    parts = [
        fake_partition("/dev/sda2", "/"),
        fake_partition("/dev/sda1", "/boot/efi", "vfat"),
        fake_partition("/dev/md0", "/srv/storage1"),
        fake_partition("/dev/md0", "/srv/storage1/bind"),        # same device: only the shortest mount point
        fake_partition("/dev/loop3", "/snap/core/1", "squashfs"),
        fake_partition("overlay", "/var/lib/docker/overlay2/x", "overlay"),
        fake_partition("/dev/sdc1", "/var/lib/docker/vol", "ext4"),
        fake_partition("/dev/sdd1", "/mnt/gone"),                # usage lookup fails: skipped, not fatal
    ]
    monkeypatch.setattr(glances_api.psutil, "disk_partitions", lambda all=False: parts)

    def usage(path):
        if path == "/mnt/gone":
            raise OSError("stale")
        return fake_usage()
    monkeypatch.setattr(glances_api.psutil, "disk_usage", usage)
    rows = glances_api._fs()
    assert [r["mnt_point"] for r in rows] == ["/", "/srv/storage1"]
    assert rows[1] == {"device_name": "/dev/md0", "fs_type": "ext4", "mnt_point": "/srv/storage1",
                       "size": 1000, "used": 250, "free": 750, "percent": 25.0, "key": "mnt_point"}


def test_network_reports_deltas_and_skips_loopback_and_containers(monkeypatch):
    from collections import namedtuple
    C = namedtuple("C", "bytes_sent bytes_recv")
    state = {"n": 0}

    def counters(pernic=False):
        state["n"] += 1
        base = 1000 * state["n"]
        return {"lo": C(5, 5), "eth0": C(base, base * 2), "docker0": C(1, 1), "veth1234": C(1, 1)}
    monkeypatch.setattr(glances_api.psutil, "net_io_counters", counters)
    monkeypatch.setattr(glances_api.psutil, "net_if_stats", lambda: {})
    first = glances_api._network()
    assert [r["interface_name"] for r in first] == ["eth0"]
    assert first[0]["bytes_recv"] == 0 and first[0]["time_since_update"] == 1  # nothing to compare with yet
    second = glances_api._network()[0]
    assert second["bytes_sent"] == 1000 and second["bytes_recv"] == 2000
    assert second["bytes_recv_rate_per_sec"] > 0 and second["time_since_update"] > 0
    assert second["bytes_recv_gauge"] == 4000


def test_raid_plugin_uses_the_glances_shape(monkeypatch):
    from nas_monitor import monitor
    monkeypatch.setattr(monitor, "get_raid_arrays", lambda: [
        {"name": "md0", "active": True, "level": "raid1", "health": "warning", "working_devices": 1, "expected_devices": 2,
         "devices": [{"device": "/dev/sda1", "role": "0"}, {"device": "/dev/sdb1", "role": "faulty"}],
         "progress_action": None, "progress_percent": None},
    ])
    raid = glances_api._raid()
    assert raid["md0"]["status"] == "active" and raid["md0"]["type"] == "raid1"
    assert raid["md0"]["components"] == {"sda1": 0, "sdb1": -1}
    assert raid["md0"]["config"] == "U_" and raid["md0"]["available"] == 1 and raid["md0"]["used"] == 2
    assert raid["md0"]["health"] == "warning"


def test_alert_plugin_maps_active_alerts(monkeypatch):
    from nas_monitor import alerts
    monkeypatch.setattr(alerts, "get_overview", lambda history_limit=0: {"active": [
        {"key": "service_down:smbd", "kind": "service_down", "subject": "smbd", "severity": "critical",
         "since": "2027-01-01T10:00:00+00:00", "acked": False},
        {"key": "reboot_required", "kind": "reboot_required", "subject": "", "severity": "info",
         "since": "garbage", "acked": True},
    ]})
    rows = glances_api._alert()
    assert rows[0]["state"] == "CRITICAL" and rows[0]["begin"] == 1798797600 and rows[0]["end"] == -1
    assert rows[0]["desc"] == "service_down: smbd"
    assert rows[1]["state"] == "CAREFUL" and rows[1]["desc"] == "reboot_required" and rows[1]["acked"] is True


def test_one_failing_plugin_does_not_break_the_rest(monkeypatch):
    def boom():
        raise RuntimeError("nope")
    monkeypatch.setitem(glances_api._BUILDERS, "fs", boom)
    monkeypatch.setitem(glances_api._BUILDERS, "raid", boom)
    glances_api.reset_cache()
    body, status = glances_api.answer("all")
    assert status == 200 and body["fs"] == [] and body["raid"] == {} and body["cpu"]["total"] >= 0


def test_snapshot_is_cached_briefly(monkeypatch):
    calls = {"n": 0}

    def builder():
        calls["n"] += 1
        return {}
    monkeypatch.setitem(glances_api._BUILDERS, "core", builder)
    glances_api.reset_cache()
    glances_api.snapshot()
    glances_api.snapshot()
    assert calls["n"] == 1


# --------------------------------------------------------------------------
# nginx: the marker can only be set by the dedicated listener
# --------------------------------------------------------------------------


def _server_blocks():
    text = (ROOT / "nginx" / "nas-monitor.conf").read_text()
    return re.split(r"\n(?=server \{)", text)


def test_nginx_https_listener_strips_the_marker():
    https = next(b for b in _server_blocks() if "listen 443" in b)
    assert 'proxy_set_header X-Nas-Glances "";' in https
    assert "X-Nas-Glances 1" not in https


def test_nginx_glances_listener_is_lan_only_and_sets_the_marker():
    block = next(b for b in _server_blocks() if "listen 61208" in b)
    assert "proxy_set_header X-Nas-Glances 1;" in block
    assert "deny all;" in block and "192.168.0.0/16" in block
    assert block.index("allow 192.168.0.0/16") < block.index("deny all;")
    assert "location / {\n        return 404;" in block
    assert "proxy_pass http://127.0.0.1:8420/glances$request_uri;" in block
    assert "return 301" not in block


def test_the_marker_header_name_matches_between_nginx_and_app():
    assert glances_api.MARKER_HEADER == "X-Nas-Glances"
    assert "X-Nas-Glances" in (ROOT / "nginx" / "nas-monitor.conf").read_text()
