"""Scrub schedule/control and smartd config management, against a fake
/sys/block tree, temp config files and a scripted systemctl."""
from __future__ import annotations

import os

import pytest

from nas_monitor import health_schedule as hs
from nas_monitor import state_store


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, "STATE_DIR", str(tmp_path / "state"))
    sys_block = tmp_path / "sys"
    sys_block.mkdir()
    monkeypatch.setattr(hs, "MD_SYS", str(sys_block))
    monkeypatch.setattr(hs, "AUTOCHECK_CONF", str(tmp_path / "default-mdadm"))
    monkeypatch.setattr(hs, "CRON_MDADM", str(tmp_path / "cron-mdadm"))
    monkeypatch.setattr(hs, "SMARTD_CONF", str(tmp_path / "smartd.conf"))
    monkeypatch.setattr(hs, "SMARTD_BACKUP", str(tmp_path / "smartd.conf.bak"))
    monkeypatch.setattr(hs, "SMARTD_RUNNER", str(tmp_path / "smartd-runner"))
    return tmp_path


class Systemctl:
    """Scripted systemctl: props per unit, and a record of every call."""

    def __init__(self):
        self.props = {}
        self.calls = []
        self.fail = set()
        self.active = {"smartmontools": "active"}

    def __call__(self, *args, timeout=20):
        self.calls.append(args)
        verb = args[0]
        if verb == "show":
            unit = args[-1]
            wanted = [args[i + 1] for i, a in enumerate(args) if a == "-p"]
            data = self.props.get(unit)
            if data is None:
                return 0, "LoadState=not-found\n", ""
            return 0, "".join(f"{k}={data.get(k, '')}\n" for k in wanted), ""
        if verb == "is-active":
            state = self.active.get(args[1], "inactive")
            return (0 if state == "active" else 3), state + "\n", ""
        if verb in self.fail:
            return 1, "", f"{verb} failed"
        if verb == "restart":
            self.active[args[1]] = self.active.get("_after_restart", "active")
        return 0, "", ""


@pytest.fixture
def systemctl(monkeypatch):
    fake = Systemctl()
    monkeypatch.setattr(hs, "_systemctl", fake)
    return fake


def make_array(root, name, level="raid5", action="idle", completed="none", mismatch=0):
    base = root / "sys" / name / "md"
    base.mkdir(parents=True)
    (base / "level").write_text(level)
    (base / "sync_action").write_text(action)
    (base / "sync_completed").write_text(completed)
    (base / "mismatch_cnt").write_text(str(mismatch))


# --------------------------------------------------------------------------
# scrub status
# --------------------------------------------------------------------------


def test_status_systemd_timer_and_arrays(env, systemctl):
    systemctl.props["mdcheck_start.timer"] = {"LoadState": "loaded", "ActiveState": "active", "UnitFileState": "enabled",
                                               "NextElapseUSecRealtime": "Sun 2027-01-03 01:00:00 CET"}
    make_array(env, "md0", action="check", completed="500 / 1000", mismatch=0)
    make_array(env, "md1", level="raid0")
    (env / "sys" / "loop0").mkdir()  # not an md array
    st = hs.scrub_status({"md0": {"last_finished": "2027-01-01T10:00:00+00:00", "last_mismatch": 0}})
    assert st["method"] == "systemd" and st["next_run"].startswith("Sun 2027-01-03")
    md0, md1 = st["arrays"]
    assert md0["name"] == "md0" and md0["action"] == "check" and md0["percent"] == 50.0 and md0["supported"] is True
    assert md0["last_finished"] == "2027-01-01T10:00:00+00:00"
    assert md1["supported"] is False and md1["percent"] is None


def test_status_cron_fallback_and_none(env, systemctl):
    (env / "cron-mdadm").write_text("57 0 * * 0 root checkarray")
    (env / "default-mdadm").write_text('AUTOCHECK="true"\n')
    assert hs.scrub_status()["method"] == "cron"
    (env / "default-mdadm").write_text("AUTOCHECK=false\n")
    st = hs.scrub_status()
    assert st["method"] == "none" and st["can_enable"] is True
    os.remove(env / "cron-mdadm")
    assert hs.scrub_status()["can_enable"] is False


def test_arrays_sorted_numerically(env, systemctl):
    for n in ("md10", "md2", "md1"):
        make_array(env, n)
    assert [a["name"] for a in hs.scrub_status()["arrays"]] == ["md1", "md2", "md10"]


# --------------------------------------------------------------------------
# enabling the schedule
# --------------------------------------------------------------------------


def test_enable_systemd_timers(env, systemctl):
    systemctl.props["mdcheck_start.timer"] = {"LoadState": "loaded"}
    assert hs.enable_scrub_schedule()["success"]
    assert ("enable", "--now", "mdcheck_start.timer", "mdcheck_continue.timer") in systemctl.calls


def test_enable_systemd_failure_reports_command_error(env, systemctl):
    systemctl.props["mdcheck_start.timer"] = {"LoadState": "loaded"}
    systemctl.fail.add("enable")
    r = hs.enable_scrub_schedule()
    assert r["error_code"] == "system.command_failed" and "enable failed" in r["error_context"]["detail"]


def test_enable_cron_sets_autocheck(env, systemctl):
    (env / "cron-mdadm").write_text("x")
    (env / "default-mdadm").write_text("# comment\nAUTOCHECK=false\nOTHER=1\n")
    assert hs.enable_scrub_schedule()["success"]
    text = (env / "default-mdadm").read_text()
    assert "AUTOCHECK=true" in text and "AUTOCHECK=false" not in text and "OTHER=1" in text
    (env / "default-mdadm").write_text("OTHER=1\n")
    hs.enable_scrub_schedule()
    assert (env / "default-mdadm").read_text().splitlines()[-1] == "AUTOCHECK=true"


def test_enable_without_any_scheduler(env, systemctl):
    assert hs.enable_scrub_schedule()["error_code"] == "health.scrub_schedule_unavailable"


# --------------------------------------------------------------------------
# start / stop a scrub
# --------------------------------------------------------------------------


def action_of(root, name):
    return (root / "sys" / name / "md" / "sync_action").read_text()


def test_start_and_stop_scrub(env):
    make_array(env, "md0")
    assert hs.scrub_control("md0", "start")["success"] and action_of(env, "md0") == "check"
    assert hs.scrub_control("md0", "start")["error_code"] == "health.scrub_busy"
    assert hs.scrub_control("md0", "stop")["success"] and action_of(env, "md0") == "idle"
    assert hs.scrub_control("md0", "stop")["error_code"] == "health.scrub_not_running"


def test_scrub_refuses_busy_unsupported_and_bad_input(env):
    make_array(env, "md0", action="recover")
    make_array(env, "md1", level="raid0")
    r = hs.scrub_control("md0", "start")
    assert r["error_code"] == "health.scrub_busy" and r["error_context"]["action"] == "recover"
    assert action_of(env, "md0") == "recover"
    r = hs.scrub_control("md1", "start")
    assert r["error_code"] == "health.scrub_unsupported" and r["error_context"]["level"] == "raid0"
    assert hs.scrub_control("md0", "explode")["error_code"] == "health.invalid_action"
    for bad in ("../etc", "md", "md0/../x", "sda", "", "md9"):
        assert hs.scrub_control(bad, "start")["error_code"] == "health.array_not_found"


# --------------------------------------------------------------------------
# smartd
# --------------------------------------------------------------------------


@pytest.fixture
def smartd(env, systemctl, monkeypatch):
    monkeypatch.setattr(hs.system_tools, "find_binary", lambda n: "/usr/sbin/smartd")
    systemctl.props["smartmontools"] = {"LoadState": "loaded"}
    (env / "smartd.conf").write_text("DEVICESCAN -d removable -n standby -m root\n")
    return env


def test_status(smartd, systemctl):
    st = hs.smartd_status()
    assert st == {"installed": True, "service": "smartmontools", "active": True, "managed": False, "backup_exists": False}


def test_apply_backs_up_original_once_and_restarts(smartd, systemctl):
    assert hs.smartd_apply()["success"]
    conf = (smartd / "smartd.conf").read_text()
    assert hs.SMARTD_MARKER in conf and "-s (S/../.././02|L/../15/./03)" in conf and conf.count("DEVICESCAN") == 1
    assert "smartd-runner" not in conf                       # the runner doesn't exist here
    assert (smartd / "smartd.conf.bak").read_text().startswith("DEVICESCAN -d removable")
    assert ("restart", "smartmontools") in systemctl.calls
    assert hs.smartd_status()["managed"] is True
    assert hs.smartd_apply()["success"]                      # again: the backup must stay the ORIGINAL
    assert (smartd / "smartd.conf.bak").read_text().startswith("DEVICESCAN -d removable")
    assert not (smartd / "smartd.conf.nas-monitor.tmp").exists()


def test_apply_keeps_debian_runner_when_present(smartd):
    (smartd / "smartd-runner").write_text("#!/bin/sh")
    hs.smartd_apply()
    assert f"-m root -M exec {smartd / 'smartd-runner'}" in (smartd / "smartd.conf").read_text()


def test_apply_rolls_back_when_smartd_does_not_start(smartd, systemctl):
    original = (smartd / "smartd.conf").read_text()
    systemctl.active["_after_restart"] = "failed"
    r = hs.smartd_apply()
    assert r["error_code"] == "health.smartd_failed_restored"
    assert (smartd / "smartd.conf").read_text() == original
    assert sum(1 for c in systemctl.calls if c[0] == "restart") == 2   # new config, then the restored one


def test_apply_rolls_back_a_missing_original_by_removing_the_file(smartd, systemctl):
    os.remove(smartd / "smartd.conf")
    systemctl.active["_after_restart"] = "failed"
    assert hs.smartd_apply()["error_code"] == "health.smartd_failed_restored"
    assert not (smartd / "smartd.conf").exists()


def test_apply_requires_smartd_and_service(env, systemctl, monkeypatch):
    monkeypatch.setattr(hs.system_tools, "find_binary", lambda n: None)
    assert hs.smartd_apply()["error_code"] == "system.tool_missing"
    monkeypatch.setattr(hs.system_tools, "find_binary", lambda n: "/usr/sbin/smartd")
    assert hs.smartd_apply()["error_code"] == "health.smartd_service_missing"


def test_falls_back_to_smartd_service_name(env, systemctl, monkeypatch):
    monkeypatch.setattr(hs.system_tools, "find_binary", lambda n: "/usr/sbin/smartd")
    systemctl.props["smartd"] = {"LoadState": "loaded"}
    systemctl.active["smartd"] = "active"
    assert hs.smartd_status()["service"] == "smartd"


def test_restore_puts_the_original_back(smartd, systemctl):
    original = (smartd / "smartd.conf").read_text()
    assert hs.smartd_restore()["error_code"] == "health.smartd_no_backup"
    hs.smartd_apply()
    assert hs.smartd_restore()["success"]
    assert (smartd / "smartd.conf").read_text() == original
    assert hs.smartd_status()["managed"] is False


def test_restore_reports_a_service_that_wont_restart(smartd, systemctl):
    hs.smartd_apply()
    systemctl.active["_after_restart"] = "failed"
    assert hs.smartd_restore()["error_code"] == "health.smartd_restart_failed"


# --------------------------------------------------------------------------
# routes
# --------------------------------------------------------------------------


@pytest.fixture
def client():
    from nas_monitor import app as app_module
    return app_module.app.test_client()


def test_routes(env, systemctl, client, monkeypatch):
    make_array(env, "md0")
    data = client.get("/api/health-schedule").get_json()
    assert data["scrub"]["arrays"][0]["name"] == "md0" and "smartd" in data
    assert client.post("/api/health-schedule/scrub/md0/start").get_json() == {"success": True}
    r = client.post("/api/health-schedule/scrub/md0/start")
    assert r.status_code == 400 and r.get_json()["error_code"] == "health.scrub_busy"
    assert client.post("/api/health-schedule/scrub/md0/stop").status_code == 200
    r = client.post("/api/health-schedule/scrub/md0/pause")
    assert r.status_code == 400 and r.get_json()["error_code"] == "health.invalid_action"
    assert client.post("/api/health-schedule/scrub/enable").get_json()["error_code"] == "health.scrub_schedule_unavailable"
    assert client.post("/api/health-schedule/smartd/restore").get_json()["error_code"] == "health.smartd_no_backup"
    from nas_monitor import oplog
    logged = {(e["category"], e["action"], e["status"]) for e in oplog.list_events()}
    assert ("health", "scrub_start", "success") in logged and ("health", "scrub_start", "failure") in logged
