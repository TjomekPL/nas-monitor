"""Alert engine: config, confirmation/reminder/resolve lifecycle, every
check against mocked system state, SMTP, and the HTTP routes."""
from __future__ import annotations

import os
import smtplib
import ssl

import pytest

from nas_monitor import alert_texts, alerts, state_store

NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def fresh_state(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, "STATE_DIR", str(tmp_path))
    return tmp_path


def email_cfg(**over):
    cfg = alerts.default_config()
    cfg["email"].update({"enabled": True, "host": "smtp.example.org", "from": "nas@example.org", "to": ["me@example.org"]})
    cfg["email"].update(over)
    return cfg


def blank_state():
    return alerts._default_state()


def cond(kind="service_down", subject="smbd", severity="critical", confirm=2, level=None, params=None):
    return alerts._cond(kind, subject, severity, params or {}, confirm=confirm, level=level)


# --------------------------------------------------------------------------
# texts
# --------------------------------------------------------------------------


def test_every_kind_has_texts_in_both_languages():
    for lang in alert_texts.LANGUAGES:
        for kind in alerts.KIND_CHECK:
            raised = alert_texts.describe(lang, kind, "x", {}, resolved=False)
            resolved = alert_texts.describe(lang, kind, "x", {}, resolved=True)
            assert raised and resolved and raised != resolved, (lang, kind)


def test_missing_params_render_as_question_mark_not_crash():
    assert "?" in alert_texts.describe("en", "raid_degraded", "md0", {})


def test_human_sizes_for_bytes_params():
    text = alert_texts.describe("en", "space_full", "/srv", {"percent": 91.5, "free_bytes": 5 * 1024 ** 3})
    assert "91.5%" in text and "5.0 GiB" in text


def test_digest_single_and_many_and_no_header_injection():
    entry = {"event": "raised", "severity": "critical", "kind": "service_down", "subject": "smbd", "params": {}, "at": NOW}
    subject, body = alert_texts.render_digest("en", "nas\r\nBcc: x@y", [entry], NOW)
    assert "\n" not in subject and "\r" not in subject
    assert "smbd" in body and "[CRITICAL]" in body
    subject, body = alert_texts.render_digest("pl", "nas", [entry, dict(entry, event="resolved")], NOW)
    assert subject == "[nas] Alerty NAS: 2"
    assert "[OK]" in body and "[KRYTYCZNY]" in body


def test_unknown_language_falls_back_to_polish():
    assert alert_texts.describe("xx", "service_down", "smbd", {}) == alert_texts.describe("pl", "service_down", "smbd", {})


# --------------------------------------------------------------------------
# config
# --------------------------------------------------------------------------


def test_defaults_when_nothing_stored():
    cfg = alerts.load_config()
    assert cfg["enabled"] is True and cfg["email"]["enabled"] is False
    assert cfg["space_warn_percent"] == 90 and set(cfg["rules"]) == set(alerts.RULES)


def test_save_partial_keeps_other_fields_and_masks_password():
    r = alerts.save_config({"email": {"host": "smtp.example.org", "username": "u", "password": "secret", "from": "a@b.c", "to": ["x@y.z"]}})
    assert r["success"], r
    assert "password" not in r["config"]["email"] and r["config"]["email"]["password_set"] is True
    alerts.save_config({"space_warn_percent": 80})
    cfg = alerts.load_config()
    assert cfg["email"]["password"] == "secret" and cfg["space_warn_percent"] == 80
    alerts.save_config({"email": {"password": ""}})  # empty = keep
    assert alerts.load_config()["email"]["password"] == "secret"
    alerts.save_config({"email": {"clear_password": True}})
    assert alerts.load_config()["email"]["password"] == ""


@pytest.mark.parametrize("update,code,field", [
    ({"enabled": "yes"}, "alerts.invalid_value", "enabled"),
    ({"language": "de"}, "alerts.invalid_value", "language"),
    ({"space_warn_percent": 10}, "alerts.invalid_number", "space_warn_percent"),
    ({"space_warn_percent": True}, "alerts.invalid_number", "space_warn_percent"),
    ({"repeat_hours": 0}, "alerts.invalid_number", "repeat_hours"),
    ({"rules": {"nope": True}}, "alerts.invalid_value", "rules"),
    ({"rules": {"raid": "x"}}, "alerts.invalid_value", "rules"),
    ({"services": ["ok", "-bad"]}, "alerts.invalid_value", "services"),
    ({"services": "smbd"}, "alerts.invalid_value", "services"),
    ({"email": {"host": "bad host"}}, "alerts.invalid_value", "email.host"),
    ({"email": {"port": 0}}, "alerts.invalid_value", "email.port"),
    ({"email": {"port": 70000}}, "alerts.invalid_value", "email.port"),
    ({"email": {"security": "tls13"}}, "alerts.invalid_value", "email.security"),
    ({"email": {"username": "a\nb"}}, "alerts.invalid_value", "email.username"),
    ({"email": {"password": "a\nb"}}, "alerts.invalid_value", "email.password"),
])
def test_invalid_config_rejected(update, code, field):
    r = alerts.save_config(update)
    assert not r["success"] and r["error_code"] == code
    assert r["error_context"].get("field") == field


def test_invalid_recipients():
    assert alerts.save_config({"email": {"to": ["not-an-address"]}})["error_code"] == "alerts.invalid_address"
    assert alerts.save_config({"email": {"from": "a b@c.d"}})["error_code"] == "alerts.invalid_address"
    assert alerts.save_config({"email": {"to": [f"u{i}@x.y" for i in range(6)]}})["error_code"] == "alerts.too_many_recipients"
    assert alerts.save_config({"email": {"to": ["a@b.c\nBcc: x@y.z"]}})["error_code"] == "alerts.invalid_address"


def test_recipients_string_is_split_and_deduplicated():
    r = alerts.save_config({"email": {"to": "a@b.c, d@e.f;a@b.c"}})
    assert r["success"] and r["config"]["email"]["to"] == ["a@b.c", "d@e.f"]


def test_enabling_email_requires_complete_settings():
    r = alerts.save_config({"email": {"enabled": True}})
    assert r["error_code"] == "alerts.email_incomplete" and r["error_context"]["field"] == "host"
    r = alerts.save_config({"email": {"enabled": True, "host": "h", "from": "a@b.c"}})
    assert r["error_context"]["field"] == "to"
    r = alerts.save_config({"email": {"enabled": True, "host": "h", "from": "a@b.c", "to": ["x@y.z"], "username": "u"}})
    assert r["error_context"]["field"] == "password"
    r = alerts.save_config({"email": {"enabled": True, "host": "h", "from": "a@b.c", "to": ["x@y.z"], "username": "u", "password": "p"}})
    assert r["success"]


def test_corrupt_stored_config_degrades_to_defaults():
    state_store.save(alerts.CONFIG_FILE, {"enabled": "maybe", "space_warn_percent": 5000, "rules": {"raid": 1}, "services": "x", "email": {"port": "no"}})
    cfg = alerts.load_config()
    assert cfg == alerts.default_config()


# --------------------------------------------------------------------------
# lifecycle
# --------------------------------------------------------------------------


def step(cfg, state, conds, now, failed=(), disabled=()):
    alerts._apply(cfg, state, conds, set(failed), set(disabled), now)


def events(state):
    return [(h["event"], h["key"]) for h in state["history"]]


def test_condition_needs_confirmation_samples():
    cfg, state = alerts.default_config(), blank_state()
    step(cfg, state, [cond()], NOW)
    assert not state["active"] and state["pending"] == {"service_down:smbd": 1}
    step(cfg, state, [cond()], NOW + 60)
    assert "service_down:smbd" in state["active"] and events(state) == [("raised", "service_down:smbd")]


def test_blip_does_not_alert():
    cfg, state = alerts.default_config(), blank_state()
    step(cfg, state, [cond()], NOW)
    step(cfg, state, [], NOW + 60)
    step(cfg, state, [cond()], NOW + 120)
    assert not state["active"] and state["history"] == []


def test_confirm_one_raises_immediately():
    cfg, state = alerts.default_config(), blank_state()
    step(cfg, state, [cond(confirm=1)], NOW)
    assert "service_down:smbd" in state["active"]


def test_resolved_when_condition_disappears():
    cfg, state = email_cfg(), blank_state()
    step(cfg, state, [cond(confirm=1)], NOW)
    step(cfg, state, [], NOW + 60)
    assert not state["active"]
    assert events(state) == [("raised", "service_down:smbd"), ("resolved", "service_down:smbd")]
    assert [e["event"] for e in state["outbox"]] == ["raised", "resolved"]


def test_reminder_only_after_repeat_interval():
    cfg, state = email_cfg(), blank_state()
    step(cfg, state, [cond(confirm=1)], NOW)
    step(cfg, state, [cond(confirm=1)], NOW + 23 * 3600)
    assert [h["event"] for h in state["history"]] == ["raised"]
    step(cfg, state, [cond(confirm=1)], NOW + 24 * 3600 + 1)
    assert [h["event"] for h in state["history"]] == ["raised", "reminder"]
    step(cfg, state, [cond(confirm=1)], NOW + 25 * 3600)  # next reminder is 24h after the last one
    assert len(state["history"]) == 2


def test_info_alerts_never_remind():
    cfg, state = alerts.default_config(), blank_state()
    info = cond("raid_rebuild", "md0", "info", confirm=1)
    step(cfg, state, [info], NOW)
    step(cfg, state, [info], NOW + 100 * 3600)
    assert [h["event"] for h in state["history"]] == ["raised"]


def test_acknowledged_alert_sends_no_reminder_and_no_resolved_mail():
    cfg, state = email_cfg(), blank_state()
    step(cfg, state, [cond(confirm=1)], NOW)
    state["active"]["service_down:smbd"]["acked"] = True
    step(cfg, state, [cond(confirm=1)], NOW + 48 * 3600)
    assert [h["event"] for h in state["history"]] == ["raised"]
    step(cfg, state, [], NOW + 49 * 3600)
    assert state["history"][-1]["event"] == "resolved" and state["history"][-1]["emailed"] is None
    assert [e["event"] for e in state["outbox"]] == ["raised"]


def test_escalation_reraises_and_unacks():
    cfg, state = alerts.default_config(), blank_state()
    step(cfg, state, [cond("space_full", "/srv", "warning", confirm=1)], NOW)
    state["active"]["space_full:/srv"]["acked"] = True
    step(cfg, state, [cond("space_full", "/srv", "critical", confirm=1)], NOW + 60)
    alert = state["active"]["space_full:/srv"]
    assert alert["severity"] == "critical" and alert["acked"] is False
    assert [h["event"] for h in state["history"]] == ["raised", "raised"]


def test_higher_level_renotifies_even_when_acked():
    cfg, state = alerts.default_config(), blank_state()
    step(cfg, state, [cond("smart_realloc", "sda", "warning", confirm=1, level=8)], NOW)
    state["active"]["smart_realloc:sda"]["acked"] = True
    step(cfg, state, [cond("smart_realloc", "sda", "warning", confirm=1, level=8)], NOW + 60)
    assert len(state["history"]) == 1 and state["active"]["smart_realloc:sda"]["acked"] is True
    step(cfg, state, [cond("smart_realloc", "sda", "warning", confirm=1, level=9)], NOW + 120)
    assert len(state["history"]) == 2 and state["active"]["smart_realloc:sda"]["acked"] is False


def test_failed_check_keeps_its_alerts_and_never_reads_as_all_clear():
    cfg, state = alerts.default_config(), blank_state()
    step(cfg, state, [cond(confirm=1)], NOW)
    step(cfg, state, [], NOW + 60, failed={"services"})
    assert "service_down:smbd" in state["active"] and len(state["history"]) == 1


def test_disabled_check_drops_alerts_quietly():
    cfg, state = email_cfg(), blank_state()
    step(cfg, state, [cond(confirm=1)], NOW)
    step(cfg, state, [], NOW + 60, disabled={"services"})
    assert not state["active"] and [h["event"] for h in state["history"]] == ["raised"]


def test_no_outbox_when_email_off():
    cfg, state = alerts.default_config(), blank_state()
    step(cfg, state, [cond(confirm=1)], NOW)
    assert state["outbox"] == [] and state["history"][0]["emailed"] is None


def test_history_is_capped():
    cfg, state = alerts.default_config(), blank_state()
    for i in range(alerts.HISTORY_LIMIT + 30):
        step(cfg, state, [cond(subject=f"s{i}", confirm=1)], NOW + i)
    assert len(state["history"]) == alerts.HISTORY_LIMIT


# --------------------------------------------------------------------------
# checks
# --------------------------------------------------------------------------


def write_md(root, name, **files):
    base = root / name / "md"
    base.mkdir(parents=True)
    for leaf, value in files.items():
        (base / leaf).write_text(str(value))


def test_raid_check_degraded_rebuild_and_mismatch(monkeypatch, tmp_path):
    write_md(tmp_path, "md0", sync_action="recover", mismatch_cnt=0)
    write_md(tmp_path, "md1", sync_action="idle", mismatch_cnt=16)
    write_md(tmp_path, "md2", sync_action="idle", mismatch_cnt=16)
    monkeypatch.setattr(alerts, "_SYS_BLOCK", str(tmp_path))
    arrays = [
        {"name": "md0", "level": "raid5", "active": True, "is_degraded": True, "working_devices": 2, "expected_devices": 3,
         "progress_action": "recovery", "progress_percent": 12.5, "progress_waiting": False},
        {"name": "md1", "level": "raid5", "active": True, "is_degraded": False, "progress_action": None, "progress_percent": None},
        {"name": "md2", "level": "raid1", "active": True, "is_degraded": False, "progress_action": None, "progress_percent": None},
    ]
    monkeypatch.setattr(alerts.monitor, "get_raid_arrays", lambda: arrays)
    keys = {c["key"]: c for c in alerts._check_raid(alerts.default_config(), blank_state(), NOW)}
    assert keys["raid_degraded:md0"]["severity"] == "critical" and keys["raid_degraded:md0"]["params"] == {"working": 2, "expected": 3}
    assert keys["raid_rebuild:md0"]["severity"] == "info" and keys["raid_rebuild:md0"]["confirm"] == 1
    assert keys["raid_mismatch:md1"]["params"] == {"count": 16}
    assert "raid_mismatch:md2" not in keys  # raid1 mismatches are routinely benign


def test_raid_inactive_is_its_own_kind(monkeypatch, tmp_path):
    monkeypatch.setattr(alerts, "_SYS_BLOCK", str(tmp_path))
    monkeypatch.setattr(alerts.monitor, "get_raid_arrays", lambda: [
        {"name": "md0", "level": "raid5", "active": False, "is_degraded": True, "working_devices": 1, "expected_devices": 3}])
    assert [c["kind"] for c in alerts._check_raid(alerts.default_config(), blank_state(), NOW)] == ["raid_inactive"]


def test_scrub_bookkeeping_records_finish_time(monkeypatch, tmp_path):
    write_md(tmp_path, "md0", sync_action="check", mismatch_cnt=0)
    monkeypatch.setattr(alerts, "_SYS_BLOCK", str(tmp_path))
    monkeypatch.setattr(alerts.monitor, "get_raid_arrays", lambda: [
        {"name": "md0", "level": "raid5", "active": True, "is_degraded": False, "progress_action": "check", "progress_percent": 40.0}])
    state = blank_state()
    alerts._check_raid(alerts.default_config(), state, NOW)
    assert state["scrub"]["md0"]["running"] is True and state["scrub"]["md0"]["last_finished"] is None
    (tmp_path / "md0" / "md" / "sync_action").write_text("idle")
    (tmp_path / "md0" / "md" / "mismatch_cnt").write_text("0")
    alerts._check_raid(alerts.default_config(), state, NOW + 3600)
    assert state["scrub"]["md0"]["running"] is False and state["scrub"]["md0"]["last_finished"]
    assert state["scrub"]["md0"]["last_mismatch"] == 0


def smart(**attrs):
    base = {"available": True, "passed": True, "temperature_c": 35, "attributes": {}, "selftest_failed": None}
    base.update(attrs)
    return base


def run_smart(monkeypatch, data, state=None, cfg=None):
    monkeypatch.setattr(alerts.monitor, "list_disks", lambda: [{"name": "sda", "path": "/dev/sda", "model": "WD Red"}])
    monkeypatch.setattr(alerts.monitor, "get_smart_health", lambda p: data)
    return {c["key"]: c for c in alerts._check_smart(cfg or alerts.default_config(), state or blank_state(), NOW)}


def test_smart_healthy_disk_is_quiet(monkeypatch):
    assert run_smart(monkeypatch, smart()) == {}


def test_smart_unavailable_disk_is_skipped(monkeypatch):
    assert run_smart(monkeypatch, {"available": False}) == {}


def test_smart_conditions(monkeypatch):
    got = run_smart(monkeypatch, smart(passed=False, temperature_c=60, selftest_failed=True,
                                        attributes={"pending_sectors": 2, "offline_uncorrectable": 1, "reallocated_sectors": 8, "percentage_used": 95}))
    assert got["smart_failed:sda"]["severity"] == "critical"
    assert got["smart_pending:sda"]["params"]["count"] == 3 and got["smart_pending:sda"]["level"] == 3
    assert got["smart_realloc:sda"]["severity"] == "warning" and got["smart_realloc:sda"]["level"] == 8
    assert got["smart_wear:sda"]["params"]["percent"] == 95
    assert got["smart_temp:sda"]["params"]["temp"] == 60
    assert got["smart_selftest:sda"]["severity"] == "critical"
    assert all(c["params"]["model"] == "WD Red" and c["confirm"] == 1 for c in got.values())


def test_smart_temperature_hysteresis(monkeypatch):
    hot = smart(temperature_c=54)
    assert run_smart(monkeypatch, hot) == {}
    state = blank_state()
    state["active"]["smart_temp:sda"] = {}
    assert "smart_temp:sda" in run_smart(monkeypatch, hot, state)  # 54 >= 55-3 while already active
    assert run_smart(monkeypatch, smart(temperature_c=51), state) == {}


def mounts_file(tmp_path, monkeypatch, lines):
    path = tmp_path / "mounts"
    path.write_text("\n".join(lines) + "\n")
    monkeypatch.setattr(alerts, "_PROC_MOUNTS", str(path))


class FakeVfs:
    def __init__(self, used_pct, total=1000):
        self.f_frsize = 1
        self.f_blocks = total
        self.f_bfree = total - int(total * used_pct / 100)
        self.f_bavail = self.f_bfree


def test_space_check_thresholds_dedup_and_skips(monkeypatch, tmp_path):
    mounts_file(tmp_path, monkeypatch, [
        "/dev/md0 /srv/data ext4 rw 0 0",
        "/dev/md0 /srv/bind ext4 rw 0 0",            # same device again: ignored
        "/dev/sda1 /boot/efi vfat rw 0 0",            # not a data filesystem
        "tmpfs /run tmpfs rw 0 0",
        "overlay /var/lib/docker/overlay2/x overlay rw 0 0",
        "/dev/sdb1 /var/lib/docker/vol ext4 rw 0 0",  # docker internals
        "/dev/sdc1 /mnt/with\\040space ext4 rw 0 0",
    ])
    usage = {"/srv/data": 92, "/mnt/with space": 50}
    monkeypatch.setattr(alerts.os, "statvfs", lambda m: FakeVfs(usage[m]))
    got = {c["key"]: c for c in alerts._check_space(alerts.default_config(), blank_state(), NOW)}
    assert list(got) == ["space_full:/srv/data"]
    assert got["space_full:/srv/data"]["severity"] == "warning" and got["space_full:/srv/data"]["params"]["percent"] == 92.0


def test_space_critical_and_hysteresis(monkeypatch, tmp_path):
    mounts_file(tmp_path, monkeypatch, ["/dev/md0 /srv ext4 rw 0 0"])
    level = {"v": 98}
    monkeypatch.setattr(alerts.os, "statvfs", lambda m: FakeVfs(level["v"]))
    assert alerts._check_space(alerts.default_config(), blank_state(), NOW)[0]["severity"] == "critical"
    level["v"] = 89
    assert alerts._check_space(alerts.default_config(), blank_state(), NOW) == []
    state = blank_state()
    state["active"]["space_full:/srv"] = {}
    assert alerts._check_space(alerts.default_config(), state, NOW)  # 89 >= 90-2 while active
    level["v"] = 87
    assert alerts._check_space(alerts.default_config(), state, NOW) == []


def test_space_uses_configured_threshold(monkeypatch, tmp_path):
    mounts_file(tmp_path, monkeypatch, ["/dev/md0 /srv ext4 rw 0 0"])
    monkeypatch.setattr(alerts.os, "statvfs", lambda m: FakeVfs(75))
    cfg = alerts.default_config()
    cfg["space_warn_percent"] = 70
    assert [c["kind"] for c in alerts._check_space(cfg, blank_state(), NOW)] == ["space_full"]


def test_space_unreadable_mounts_is_unavailable(monkeypatch, tmp_path):
    monkeypatch.setattr(alerts, "_PROC_MOUNTS", str(tmp_path / "missing"))
    with pytest.raises(alerts._Unavailable):
        alerts._check_space(alerts.default_config(), blank_state(), NOW)


def test_quota_check(monkeypatch):
    monkeypatch.setattr(alerts.smb_shares, "list_shares", lambda: {"shares": [
        {"name": "downloads", "path": "/srv/d"}, {"name": "free", "path": "/srv/f"}, {"name": "full", "path": "/srv/x"}, {"name": "nopath"}]})
    info = {
        "/srv/d": {"limit_bytes": 1000, "used_bytes": 950},
        "/srv/f": {"limit_bytes": None, "used_bytes": None},
        "/srv/x": {"limit_bytes": 1000, "used_bytes": 1000},
    }
    monkeypatch.setattr(alerts.quota, "get_share_quota", lambda p, c=None: info[p])
    got = {c["key"]: c for c in alerts._check_quota(alerts.default_config(), blank_state(), NOW)}
    assert got["quota_full:downloads"]["severity"] == "warning" and got["quota_full:downloads"]["params"]["percent"] == 95.0
    assert got["quota_full:full"]["severity"] == "critical"
    assert set(got) == {"quota_full:downloads", "quota_full:full"}


SYSTEMCTL_OUT = """Id=smbd.service
LoadState=loaded
ActiveState=active
UnitFileState=enabled

Id=nmbd.service
LoadState=loaded
ActiveState=inactive
UnitFileState=enabled

Id=nginx.service
LoadState=loaded
ActiveState=failed
UnitFileState=disabled

Id=docker.service
LoadState=loaded
ActiveState=inactive
UnitFileState=disabled

Id=fail2ban.service
LoadState=not-found
ActiveState=inactive
UnitFileState=
"""


def test_services_check(monkeypatch):
    seen = {}

    def fake_run(cmd, timeout=8, **kw):
        seen["cmd"] = cmd
        return 0, SYSTEMCTL_OUT, ""

    monkeypatch.setattr(alerts.system_tools, "find_binary", lambda n: "/bin/systemctl")
    monkeypatch.setattr(alerts.system_tools, "run", fake_run)
    got = {c["key"] for c in alerts._check_services(alerts.default_config(), blank_state(), NOW)}
    assert got == {"service_down:nmbd", "service_down:nginx"}  # enabled+stopped, and failed; disabled+stopped is intentional
    assert seen["cmd"][-6:] == alerts.default_config()["services"]


def test_services_check_unavailable(monkeypatch):
    monkeypatch.setattr(alerts.system_tools, "find_binary", lambda n: None)
    with pytest.raises(alerts._Unavailable):
        alerts._check_services(alerts.default_config(), blank_state(), NOW)
    monkeypatch.setattr(alerts.system_tools, "find_binary", lambda n: "/bin/systemctl")
    monkeypatch.setattr(alerts.system_tools, "run", lambda *a, **k: (1, "", "boom"))
    with pytest.raises(alerts._Unavailable):
        alerts._check_services(alerts.default_config(), blank_state(), NOW)
    cfg = alerts.default_config()
    cfg["services"] = []
    assert alerts._check_services(cfg, blank_state(), NOW) == []


def test_docker_check(monkeypatch):
    containers = [
        {"id": "1", "name": "ok", "state": "running", "status": "Up 2 hours"},
        {"id": "2", "name": "sick", "state": "running", "status": "Up 2 hours (unhealthy)"},
        {"id": "3", "name": "loop", "state": "restarting", "status": "Restarting (1) 5 seconds ago"},
        {"id": "4", "name": "crash", "state": "exited", "status": "Exited (1) 3 minutes ago"},
        {"id": "5", "name": "stopped", "state": "exited", "status": "Exited (0) 3 days ago"},
        {"id": "6", "name": "stopcmd", "state": "exited", "status": "Exited (137) 3 days ago"},
        {"id": "7", "name": "term", "state": "exited", "status": "Exited (143) 3 days ago"},
    ]
    monkeypatch.setattr(alerts.docker_manage, "list_containers", lambda: {"available": True, "containers": containers})
    got = {c["key"]: c for c in alerts._check_docker(alerts.default_config(), blank_state(), NOW)}
    assert set(got) == {"container_unhealthy:sick", "container_crashed:loop", "container_crashed:crash"}


def test_docker_unavailable_keeps_alerts(monkeypatch):
    monkeypatch.setattr(alerts.docker_manage, "list_containers", lambda: {"available": False, "containers": []})
    with pytest.raises(alerts._Unavailable):
        alerts._check_docker(alerts.default_config(), blank_state(), NOW)


def test_reboot_check(monkeypatch):
    monkeypatch.setattr(alerts.system_update, "reboot_required", lambda: True)
    assert [c["kind"] for c in alerts._check_reboot(alerts.default_config(), blank_state(), NOW)] == ["reboot_required"]
    monkeypatch.setattr(alerts.system_update, "reboot_required", lambda: False)
    assert alerts._check_reboot(alerts.default_config(), blank_state(), NOW) == []


def test_updates_check(monkeypatch):
    res = {"available": True, "packages": [{"name": "a", "security": True}, {"name": "b", "security": False}, {"name": "c", "security": True}]}
    monkeypatch.setattr(alerts.system_update, "check_for_updates", lambda: res)
    got = alerts._check_updates(alerts.default_config(), blank_state(), NOW)
    assert got[0]["kind"] == "security_updates" and got[0]["params"] == {"count": 2}
    monkeypatch.setattr(alerts.system_update, "check_for_updates", lambda: {"available": True, "packages": [{"name": "b", "security": False}]})
    assert alerts._check_updates(alerts.default_config(), blank_state(), NOW) == []
    monkeypatch.setattr(alerts.system_update, "check_for_updates", lambda: {"available": True, "running": True})
    with pytest.raises(alerts._Retry):
        alerts._check_updates(alerts.default_config(), blank_state(), NOW)
    monkeypatch.setattr(alerts.system_update, "check_for_updates", lambda: {"available": True, "error_code": "system_update.refresh_failed"})
    with pytest.raises(alerts._Unavailable):
        alerts._check_updates(alerts.default_config(), blank_state(), NOW)


# --------------------------------------------------------------------------
# gathering: slow-check caching
# --------------------------------------------------------------------------


@pytest.fixture
def counting_checks(monkeypatch):
    calls = {"smart": 0, "quota": 0, "updates": 0}

    def make(name):
        def fn(cfg, state, now):
            calls[name] += 1
            return [cond("smart_realloc", "sda", "warning", confirm=1)] if name == "smart" else []
        return fn

    monkeypatch.setattr(alerts, "_FAST_CHECKS", {})
    monkeypatch.setattr(alerts, "_SLOW_CHECK_FNS", {n: make(n) for n in calls})
    return calls


def test_slow_checks_are_cached_between_ticks(counting_checks):
    cfg, state = alerts.default_config(), blank_state()
    conds, failed, _ = alerts._gather(cfg, state, NOW, False)
    assert counting_checks == {"smart": 1, "quota": 1, "updates": 1} and [c["key"] for c in conds] == ["smart_realloc:sda"]
    alerts._gather(cfg, state, NOW + 60, False)
    assert counting_checks["smart"] == 1
    conds, _, _ = alerts._gather(cfg, state, NOW + 60, False)
    assert [c["key"] for c in conds] == ["smart_realloc:sda"]  # served from the cache
    alerts._gather(cfg, state, NOW + alerts.SLOW_CHECKS["smart"] + 1, False)
    assert counting_checks["smart"] == 2 and counting_checks["updates"] == 1


def test_force_reruns_smart_and_quota_but_never_apt(counting_checks):
    cfg, state = alerts.default_config(), blank_state()
    alerts._gather(cfg, state, NOW, False)
    alerts._gather(cfg, state, NOW + 5, True)
    assert counting_checks == {"smart": 2, "quota": 2, "updates": 1}


def test_updates_recheck_after_an_update_ran(counting_checks, monkeypatch, tmp_path):
    log = tmp_path / "update.log"
    monkeypatch.setattr(alerts.system_update, "LOG_PATH", str(log))
    cfg, state = alerts.default_config(), blank_state()
    alerts._gather(cfg, state, NOW, False)
    log.write_text("done")
    os.utime(log, (NOW + 30, NOW + 30))
    alerts._gather(cfg, state, NOW + 60, False)
    assert counting_checks["updates"] == 2


def test_disabled_rule_skips_check_and_cache(counting_checks):
    cfg, state = alerts.default_config(), blank_state()
    alerts._gather(cfg, state, NOW, False)
    cfg["rules"]["smart"] = False
    conds, failed, disabled = alerts._gather(cfg, state, NOW + 60, False)
    assert "smart" in disabled and "smart" not in state["slow"] and conds == []


def test_failing_slow_check_keeps_previous_result(monkeypatch):
    state = blank_state()
    state["slow"]["smart"] = {"at": NOW - 99999, "conditions": [cond("smart_realloc", "sda", "warning", confirm=1)]}
    monkeypatch.setattr(alerts, "_FAST_CHECKS", {})

    def boom(cfg, st, now):
        raise RuntimeError("smartctl exploded")

    monkeypatch.setattr(alerts, "_SLOW_CHECK_FNS", {"smart": boom, "quota": lambda *a: [], "updates": lambda *a: []})
    conds, failed, _ = alerts._gather(alerts.default_config(), state, NOW, False)
    assert [c["key"] for c in conds] == ["smart_realloc:sda"]
    assert state["slow"]["smart"]["at"] > NOW - alerts.SLOW_CHECKS["smart"]  # retried soon, not in 30 minutes... but not immediately


def test_unavailable_fast_check_is_reported_failed(monkeypatch):
    def unavailable(cfg, st, now):
        raise alerts._Unavailable()

    monkeypatch.setattr(alerts, "_FAST_CHECKS", {"services": unavailable})
    monkeypatch.setattr(alerts, "_SLOW_CHECK_FNS", {"smart": lambda *a: [], "quota": lambda *a: [], "updates": lambda *a: []})
    _, failed, _ = alerts._gather(alerts.default_config(), blank_state(), NOW, False)
    assert failed == {"services"}


# --------------------------------------------------------------------------
# a whole tick, with mail
# --------------------------------------------------------------------------


class Sent:
    def __init__(self):
        self.calls = []
        self.fail_with = None

    def __call__(self, email_cfg, subject, body):
        self.calls.append((subject, body))
        if self.fail_with:
            return {"success": False, "error_code": self.fail_with, "error_context": {"detail": "x"}}
        return {"success": True}


@pytest.fixture
def mailer(monkeypatch):
    sent = Sent()
    monkeypatch.setattr(alerts, "_smtp_send", sent)
    monkeypatch.setattr(alerts, "_FAST_CHECKS", {})
    monkeypatch.setattr(alerts, "_SLOW_CHECK_FNS", {"smart": lambda *a: [], "quota": lambda *a: [], "updates": lambda *a: []})
    return sent


def set_fast(monkeypatch, conds):
    monkeypatch.setattr(alerts, "_FAST_CHECKS", {"services": lambda cfg, st, now: list(conds())})


def test_full_tick_raises_mails_and_resolves(monkeypatch, mailer):
    assert alerts.save_config({"email": {"enabled": True, "host": "h", "from": "a@b.c", "to": ["x@y.z"]}})["success"]
    present = {"on": True}
    set_fast(monkeypatch, lambda: [cond()] if present["on"] else [])
    alerts.run_tick(now=NOW)
    assert mailer.calls == [] and alerts.get_overview()["active"] == []       # first sample only
    alerts.run_tick(now=NOW + 60)
    assert len(mailer.calls) == 1 and "smbd" in mailer.calls[0][1]
    overview = alerts.get_overview()
    assert overview["counts"]["critical"] == 1 and overview["history"][0]["emailed"] is True and overview["outbox"] == 0
    alerts.run_tick(now=NOW + 120)
    assert len(mailer.calls) == 1                                              # no spam while it stays active
    present["on"] = False
    alerts.run_tick(now=NOW + 180)
    assert len(mailer.calls) == 2 and "[OK]" in mailer.calls[1][1]
    assert alerts.get_overview()["active"] == []


def test_two_alerts_in_one_tick_go_out_as_one_digest(monkeypatch, mailer):
    alerts.save_config({"email": {"enabled": True, "host": "h", "from": "a@b.c", "to": ["x@y.z"]}})
    set_fast(monkeypatch, lambda: [cond(confirm=1), cond(subject="nginx", confirm=1)])
    alerts.run_tick(now=NOW)
    assert len(mailer.calls) == 1 and mailer.calls[0][0].endswith("Alerty NAS: 2")


def test_failed_delivery_waits_in_outbox_and_retries_after_backoff(monkeypatch, mailer):
    alerts.save_config({"email": {"enabled": True, "host": "h", "from": "a@b.c", "to": ["x@y.z"]}})
    set_fast(monkeypatch, lambda: [cond(confirm=1)])
    mailer.fail_with = "alerts.smtp_connect_failed"
    alerts.run_tick(now=NOW)
    overview = alerts.get_overview()
    assert len(mailer.calls) == 1 and overview["outbox"] == 1
    assert overview["send"]["last_error"]["code"] == "alerts.smtp_connect_failed"
    assert overview["history"][0]["emailed"] is False
    alerts.run_tick(now=NOW + 60)
    assert len(mailer.calls) == 1                                              # inside the backoff window
    mailer.fail_with = None
    alerts.run_tick(now=NOW + alerts.RETRY_SECONDS + 1)
    overview = alerts.get_overview()
    assert len(mailer.calls) == 2 and overview["outbox"] == 0 and overview["send"]["last_error"] is None
    assert overview["history"][0]["emailed"] is True


def test_outbox_entries_expire(monkeypatch, mailer):
    alerts.save_config({"email": {"enabled": True, "host": "h", "from": "a@b.c", "to": ["x@y.z"]}})
    set_fast(monkeypatch, lambda: [cond(confirm=1)])
    mailer.fail_with = "alerts.smtp_connect_failed"
    alerts.run_tick(now=NOW)
    mailer.fail_with = None
    alerts.run_tick(now=NOW + alerts.OUTBOX_MAX_AGE_SECONDS + 10)
    assert len(mailer.calls) == 2
    assert "Alerty NAS" not in mailer.calls[1][0]  # one entry only: the stale one was dropped


def test_panel_only_mode_never_mails(monkeypatch, mailer):
    set_fast(monkeypatch, lambda: [cond(confirm=1)])
    alerts.run_tick(now=NOW)
    assert mailer.calls == [] and alerts.get_overview()["counts"]["critical"] == 1


def test_disabling_the_engine_clears_active_alerts(monkeypatch, mailer):
    set_fast(monkeypatch, lambda: [cond(confirm=1)])
    alerts.run_tick(now=NOW)
    assert alerts.get_overview()["active"]
    alerts.save_config({"enabled": False})
    alerts.run_tick(now=NOW + 60)
    assert alerts.get_overview()["active"] == []


def test_tick_survives_a_crashing_check_and_records_error(monkeypatch, mailer):
    monkeypatch.setattr(alerts, "_apply", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    result = alerts.run_tick(now=NOW)
    assert result["error"] == "boom" and "boom" in alerts.get_overview()["engine_error"]


def test_tick_is_skipped_when_another_one_runs(mailer):
    with alerts._flock(alerts.TICK_LOCK, True):
        assert alerts.run_tick(blocking=False)["ran"] is False


def test_stale_engine_flag(mailer):
    import time
    alerts.run_tick(now=time.time() - 10 * alerts.TICK_SECONDS)
    assert alerts.get_overview()["engine_stale"] is True
    alerts.run_tick(now=time.time())
    assert alerts.get_overview()["engine_stale"] is False


def test_overview_counts_and_order(mailer):
    state = blank_state()
    cfg = alerts.default_config()
    step(cfg, state, [cond("reboot_required", "", "warning", confirm=1), cond(confirm=1), cond("raid_rebuild", "md0", "info", confirm=1)], NOW)
    state["active"]["reboot_required"]["acked"] = True
    alerts._save_state(state)
    overview = alerts.get_overview()
    assert [a["severity"] for a in overview["active"]] == ["critical", "warning", "info"]
    assert overview["counts"] == {"critical": 1, "warning": 1, "info": 1, "unacked": 1}


def test_ack_and_unack_and_clear_history(mailer):
    state = blank_state()
    step(alerts.default_config(), state, [cond(confirm=1)], NOW)
    alerts._save_state(state)
    assert alerts.set_ack("service_down:smbd", True)["success"]
    assert alerts.get_overview()["active"][0]["acked"] is True
    assert alerts.set_ack("service_down:smbd", False)["success"]
    assert alerts.get_overview()["active"][0]["acked"] is False
    assert alerts.set_ack("nope", True)["error_code"] == "alerts.not_found"
    alerts.clear_history()
    assert alerts.get_overview()["history"] == []


# --------------------------------------------------------------------------
# SMTP
# --------------------------------------------------------------------------


class FakeSMTP:
    instances = []
    raise_on = {}

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.timeout, self.context = host, port, timeout, context
        self.log = []
        FakeSMTP.instances.append(self)
        if "connect" in FakeSMTP.raise_on:
            raise FakeSMTP.raise_on["connect"]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def ehlo(self):
        self.log.append("ehlo")

    def starttls(self, context=None):
        self.log.append("starttls")
        self.tls_context = context
        if "starttls" in FakeSMTP.raise_on:
            raise FakeSMTP.raise_on["starttls"]

    def login(self, user, password):
        self.log.append(("login", user, password))
        if "login" in FakeSMTP.raise_on:
            raise FakeSMTP.raise_on["login"]

    def send_message(self, msg):
        self.log.append("send")
        self.msg = msg
        if "send" in FakeSMTP.raise_on:
            raise FakeSMTP.raise_on["send"]


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.instances = []
    FakeSMTP.raise_on = {}
    monkeypatch.setattr(alerts.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(alerts.smtplib, "SMTP_SSL", FakeSMTP)
    return FakeSMTP


def test_starttls_login_and_message(smtp):
    cfg = email_cfg(username="u", password="p", to=["a@b.c", "d@e.f"])["email"]
    assert alerts._smtp_send(cfg, "Subj", "Body ąę")["success"]
    s = smtp.instances[0]
    assert s.log == ["ehlo", "starttls", "ehlo", ("login", "u", "p"), "send"]
    assert s.msg["To"] == "a@b.c, d@e.f" and s.msg["Subject"] == "Subj" and s.msg["From"] == "nas@example.org"
    assert "Body ąę" in s.msg.get_content()
    assert s.tls_context.verify_mode == ssl.CERT_REQUIRED and s.tls_context.check_hostname is True


def test_ssl_mode_uses_verifying_context_and_no_starttls(smtp):
    cfg = email_cfg(security="ssl", port=465)["email"]
    assert alerts._smtp_send(cfg, "s", "b")["success"]
    s = smtp.instances[0]
    assert "starttls" not in s.log and s.context.verify_mode == ssl.CERT_REQUIRED


def test_plain_mode_without_login(smtp):
    cfg = email_cfg(security="none", port=25)["email"]
    assert alerts._smtp_send(cfg, "s", "b")["success"]
    assert smtp.instances[0].log == ["ehlo", "send"]


@pytest.mark.parametrize("where,exc,code", [
    ("login", smtplib.SMTPAuthenticationError(535, b"bad creds"), "alerts.smtp_auth_failed"),
    ("starttls", ssl.SSLCertVerificationError("self signed"), "alerts.smtp_tls_failed"),
    ("starttls", smtplib.SMTPNotSupportedError("no STARTTLS"), "alerts.smtp_tls_failed"),
    ("send", smtplib.SMTPRecipientsRefused({"a@b.c": (550, b"no")}), "alerts.smtp_rejected"),
    ("send", smtplib.SMTPDataError(554, b"spam"), "alerts.smtp_rejected"),
    ("connect", ConnectionRefusedError("refused"), "alerts.smtp_connect_failed"),
    ("connect", TimeoutError("timed out"), "alerts.smtp_connect_failed"),
    ("send", smtplib.SMTPServerDisconnected("bye"), "alerts.smtp_connect_failed"),
])
def test_smtp_errors_map_to_codes(smtp, where, exc, code):
    smtp.raise_on[where] = exc
    result = alerts._smtp_send(email_cfg(username="u", password="p")["email"], "s", "b")
    assert result["success"] is False and result["error_code"] == code and result["error_context"]["detail"]


def test_send_test_uses_saved_settings_and_clears_last_error(smtp):
    assert alerts.send_test()["error_code"] == "alerts.email_incomplete"
    alerts.save_config({"email": {"host": "smtp.example.org", "from": "a@b.c", "to": ["x@y.z"]}})
    state = blank_state()
    state["send"]["last_error"] = {"code": "alerts.smtp_connect_failed", "context": {}}
    alerts._save_state(state)
    assert alerts.send_test() == {"success": True}
    assert alerts.get_overview()["send"]["last_error"] is None
    assert smtp.instances[0].msg["Subject"].endswith("Test powiadomień NAS")
    smtp.raise_on["connect"] = OSError("nope")
    assert alerts.send_test()["error_code"] == "alerts.smtp_connect_failed"


# --------------------------------------------------------------------------
# background thread / leader lock
# --------------------------------------------------------------------------


def test_background_is_disabled_under_test():
    assert alerts.start_background() is False


def test_only_one_process_can_lead(monkeypatch):
    monkeypatch.setattr(alerts, "_leader_fd", None)
    assert alerts._try_leader() is True
    try:
        other = os.open(os.path.join(state_store.STATE_DIR, alerts.LEADER_LOCK), os.O_RDWR)
        import fcntl
        with pytest.raises(BlockingIOError):
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.close(other)
        assert alerts._try_leader() is True  # already the leader: stays leader
    finally:
        os.close(alerts._leader_fd)


# --------------------------------------------------------------------------
# routes
# --------------------------------------------------------------------------


@pytest.fixture
def client():
    from nas_monitor import app as app_module
    return app_module.app.test_client()


def test_route_overview_and_config(client):
    assert client.get("/api/alerts").get_json()["enabled"] is True
    r = client.post("/api/alerts/config", json={"email": {"host": "h", "password": "hunter2", "from": "a@b.c", "to": ["x@y.z"]}})
    assert r.status_code == 200 and "hunter2" not in r.get_data(as_text=True)
    got = client.get("/api/alerts/config").get_json()
    assert got["config"]["email"]["password_set"] is True and "password" not in got["config"]["email"]
    bad = client.post("/api/alerts/config", json={"space_warn_percent": 1})
    assert bad.status_code == 400 and bad.get_json()["error_code"] == "alerts.invalid_number"


def test_config_save_is_logged_without_secrets(client):
    from nas_monitor import oplog
    client.post("/api/alerts/config", json={"email": {"password": "hunter2"}})
    assert "hunter2" not in str(oplog.list_events())
    assert any(e["category"] == "alerts" and e["action"] == "config_save" for e in oplog.list_events())


def test_route_test_mail(client, monkeypatch):
    client.post("/api/alerts/config", json={"email": {"host": "h", "from": "a@b.c", "to": ["x@y.z"]}})
    monkeypatch.setattr(alerts, "_smtp_send", lambda *a: {"success": True})
    assert client.post("/api/alerts/test").get_json() == {"success": True}
    monkeypatch.setattr(alerts, "_smtp_send", lambda *a: {"success": False, "error_code": "alerts.smtp_auth_failed", "error_context": {"detail": "x"}})
    r = client.post("/api/alerts/test")
    assert r.status_code == 400 and r.get_json()["error_code"] == "alerts.smtp_auth_failed"


def test_route_check_now_runs_a_forced_tick(client, monkeypatch):
    seen = {}
    monkeypatch.setattr(alerts, "run_tick", lambda force=False, **k: seen.update(force=force))
    assert client.post("/api/alerts/check").status_code == 200 and seen == {"force": True}


def test_route_ack_and_history(client):
    state = blank_state()
    step(alerts.default_config(), state, [cond(confirm=1)], NOW)
    alerts._save_state(state)
    assert client.post("/api/alerts/ack", json={"key": "service_down:smbd", "ack": True}).get_json() == {"success": True}
    assert client.get("/api/alerts").get_json()["active"][0]["acked"] is True
    assert client.post("/api/alerts/ack", json={"key": "service_down:smbd", "ack": False}).status_code == 200
    r = client.post("/api/alerts/ack", json={"key": "missing"})
    assert r.status_code == 404 and r.get_json()["error_code"] == "alerts.not_found"
    assert client.post("/api/alerts/history/clear").status_code == 200
    assert client.get("/api/alerts").get_json()["history"] == []


# --------------------------------------------------------------------------
# translations: every kind / error code the backend can produce has a string
# --------------------------------------------------------------------------

I18N_DIR = os.path.join(os.path.dirname(__file__), "..", "nas_monitor", "static", "i18n")
PY_DIR = os.path.join(os.path.dirname(__file__), "..", "nas_monitor")


def _block(text, header, indent):
    """Body of the `header: {` block that starts at the given indent."""
    import re
    m = re.search(rf"\n{' ' * indent}{header}: \{{\n(.*?)\n{' ' * indent}\}},", text, re.S)
    assert m, header
    return m.group(1)


@pytest.mark.parametrize("lang", ["pl", "en"])
def test_every_alert_kind_is_translated_in_the_ui(lang):
    text = open(os.path.join(I18N_DIR, f"{lang}.js"), encoding="utf-8").read()
    ui_alerts = _block(text, "alerts", 4)  # the kind.* templates sit inside ui.alerts
    for kind in alerts.KIND_CHECK:
        assert f'\n        {kind}: "' in ui_alerts, (lang, kind)


@pytest.mark.parametrize("lang", ["pl", "en"])
def test_every_alerts_and_health_error_code_is_translated(lang):
    import re
    text = open(os.path.join(I18N_DIR, f"{lang}.js"), encoding="utf-8").read()
    err = text[text.index("\n  err: {"):]
    err = err[: err.index("\n  },")]
    codes = set()
    for module in ("alerts.py", "health_schedule.py"):
        codes |= set(re.findall(r'"((?:alerts|health)\.[a-z_]+)"', open(os.path.join(PY_DIR, module)).read()))
    assert codes
    for code in codes:
        ns, name = code.split(".")
        ns_block = _block(err, ns, 4)
        assert f"\n      {name}: " in "\n" + ns_block, (lang, code)


@pytest.mark.parametrize("lang", ["pl", "en"])
def test_every_alert_and_health_log_entry_is_translated(lang):
    text = open(os.path.join(I18N_DIR, f"{lang}.js"), encoding="utf-8").read()
    log = text[text.index("\n  log: {"):]
    for ns, actions in (("alerts", ["config_save", "test_email", "ack", "unack", "history_clear"]),
                        ("health", ["scrub_start", "scrub_stop", "scrub_schedule_enable", "smartd_apply", "smartd_restore"])):
        body = _block(log, ns, 4)
        for action in actions:
            assert f"      {action}: {{ success:" in body and "failure:" in body, (lang, ns, action)


@pytest.mark.parametrize("lang", ["pl", "en"])
def test_every_smtp_provider_preset_has_a_hint(lang):
    import re
    js = open(os.path.join(I18N_DIR, "..", "dashboard.js"), encoding="utf-8").read()
    block = js[js.index("const ALERT_PROVIDERS = ["):]
    block = block[: block.index("];")]
    ids = re.findall(r'\{ id: "([a-z0-9]+)"', block)
    assert len(ids) >= 8
    text = open(os.path.join(I18N_DIR, f"{lang}.js"), encoding="utf-8").read()
    for pid in ids:
        assert f"\n      hint_{pid}: \"" in text, (lang, pid)


def test_smtp_presets_use_a_valid_security_and_port():
    import re
    js = open(os.path.join(I18N_DIR, "..", "dashboard.js"), encoding="utf-8").read()
    block = js[js.index("const ALERT_PROVIDERS = ["):]
    block = block[: block.index("];")]
    rows = re.findall(r'host: "([^"]+)",\s+port: (\d+), security: "(\w+)"', block)
    assert rows
    for host, port, security in rows:
        assert security in alerts.SECURITY_MODES if hasattr(alerts, "SECURITY_MODES") else security in ("starttls", "ssl", "none")
        assert 1 <= int(port) <= 65535
        assert (security == "ssl") == (port == "465"), host
