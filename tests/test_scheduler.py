"""Scheduled tasks: validation, the systemd units, CRUD, actions, and the
alert condition. (The runner has its own file: test_task_runner.py.)"""
from __future__ import annotations

import os

import pytest

from nas_monitor import remote_mounts, scheduler, state_store

RSYNC = {"name": "Nightly copy", "kind": "rsync", "source": "/srv/data", "dest": "/srv/backup/data",
         "schedule": {"type": "daily", "hour": 2, "minute": 30}}
COMMAND = {"name": "Cleanup", "kind": "command", "command": "find /tmp -mtime +7 -delete",
           "schedule": {"type": "weekly", "weekday": 6, "hour": 4, "minute": 0}}
SYSTEM = {"name": "Monthly scrub", "kind": "system", "action": "scrub", "array": "md0",
          "schedule": {"type": "monthly", "day": 1, "hour": 1, "minute": 0}}


class Systemctl:
    def __init__(self):
        self.calls: list[list[str]] = []
        self.active = False
        self.fail_enable = False

    def run(self, cmd, timeout=8, input_text=None, extra_env=None):
        self.calls.append(list(cmd))
        if cmd[0] == "systemctl" and cmd[1] == "is-active":
            return (0, "active\n", "") if self.active else (3, "inactive\n", "")
        if cmd[0] == "systemctl" and cmd[1] == "show":
            return 0, "Sat 2027-01-02 02:30:00 CET\n", ""
        if cmd[0] == "systemctl" and cmd[1] == "enable" and self.fail_enable:
            return 1, "", "Failed to enable unit"
        return 0, "", ""

    def words(self):
        return [" ".join(c[1:]) for c in self.calls]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, "STATE_DIR", str(tmp_path / "state"))
    os.makedirs(state_store.STATE_DIR, exist_ok=True)
    monkeypatch.setattr(scheduler, "UNIT_DIR", str(tmp_path / "units"))
    monkeypatch.setattr(scheduler, "LIVE_DIR", str(tmp_path))
    ctl = Systemctl()
    monkeypatch.setattr(scheduler.system_tools, "run", ctl.run)
    ctl.tmp = tmp_path
    return ctl


def make(env, data=RSYNC, **patch):
    r = scheduler.create({**data, **patch})
    assert r["success"], r
    return r["id"]


# --------------------------------------------------------------------------
# schedule -> OnCalendar
# --------------------------------------------------------------------------


@pytest.mark.parametrize("schedule,expected", [
    ({"type": "hourly", "minute": 5}, "*-*-* *:05:00"),
    ({"type": "daily", "hour": 2, "minute": 30}, "*-*-* 02:30:00"),
    ({"type": "weekly", "weekday": 0, "hour": 23, "minute": 0}, "Mon *-*-* 23:00:00"),
    ({"type": "weekly", "weekday": 6, "hour": 4, "minute": 9}, "Sun *-*-* 04:09:00"),
    ({"type": "monthly", "day": 28, "hour": 0, "minute": 0}, "*-*-28 00:00:00"),
])
def test_on_calendar(schedule, expected):
    assert scheduler.on_calendar(schedule) == expected


@pytest.mark.parametrize("schedule", [
    None, {}, {"type": "yearly"}, {"type": "daily", "minute": 0}, {"type": "daily", "hour": 24, "minute": 0},
    {"type": "daily", "hour": 1, "minute": 60}, {"type": "weekly", "hour": 1, "minute": 0, "weekday": 7},
    {"type": "monthly", "hour": 1, "minute": 0, "day": 29}, {"type": "monthly", "hour": 1, "minute": 0, "day": 0},
    {"type": "daily", "hour": True, "minute": 0}, {"type": "daily", "hour": "3", "minute": 0},
])
def test_invalid_schedules(env, schedule):
    r = scheduler.create({**RSYNC, "schedule": schedule})
    assert r["success"] is False and r["error_code"] == "tasks.invalid_value" and r["error_context"]["field"].startswith("schedule")
    assert scheduler._load() == []


# --------------------------------------------------------------------------
# validation
# --------------------------------------------------------------------------


@pytest.mark.parametrize("patch,field", [
    ({"name": ""}, "name"), ({"name": "x" * 61}, "name"), ({"name": "a\nb"}, "name"), ({"kind": "cron"}, "kind"),
    ({"enabled": "yes"}, "enabled"), ({"timeout_minutes": 0}, "timeout_minutes"), ({"timeout_minutes": 99999}, "timeout_minutes"),
    ({"source": "relative"}, "source"), ({"source": "/"}, "source"), ({"source": "/a/../b"}, "source"), ({"source": "/a//b"}, "source"),
    ({"source": "/a\nb"}, "source"), ({"dest": ""}, "dest"), ({"delete": 1}, "delete"),
    ({"excludes": "x"}, "excludes"), ({"excludes": ["ok", ""]}, "excludes"), ({"excludes": ["x"] * 51}, "excludes"),
])
def test_invalid_rsync_fields(env, patch, field):
    r = scheduler.create({**RSYNC, **patch})
    assert r["success"] is False and r["error_code"] == "tasks.invalid_value" and r["error_context"]["field"] == field


@pytest.mark.parametrize("dest", ["/", "/etc", "/etc/x", "/usr/local", "/boot", "/proc/x", "/var", "/home", "/mnt", "/srv", "/opt/nas-monitor/x", "/root"])
def test_protected_destinations(env, dest):
    r = scheduler.create({**RSYNC, "dest": dest})
    assert r["error_code"] == "tasks.dest_protected"


def test_a_directory_below_a_protected_root_is_fine(env):
    assert scheduler.create({**RSYNC, "dest": "/var/backups/x"})["success"]
    assert scheduler.create({**RSYNC, "name": "b", "dest": "/srv/backup/y"})["success"]


@pytest.mark.parametrize("source,dest", [
    ("/srv/a", "/srv/a"), ("/srv/a", "/srv/a/b"), ("/srv/a/b", "/srv/a"),
])
def test_overlapping_paths(env, source, dest):
    assert scheduler.create({**RSYNC, "source": source, "dest": dest})["error_code"] == "tasks.paths_overlap"


def test_sibling_with_shared_prefix_is_not_overlap(env):
    assert scheduler.create({**RSYNC, "source": "/srv/a", "dest": "/srv/ab"})["success"]


def test_trailing_slashes_are_normalised(env):
    task_id = make(env, source="/srv/data/", dest="/srv/backup/")
    t = scheduler.get_task(task_id)
    assert (t["source"], t["dest"]) == ("/srv/data", "/srv/backup")


@pytest.mark.parametrize("patch,field", [
    ({"command": ""}, "command"), ({"command": "x" * 2001}, "command"), ({"command": "a\x00b"}, "command"), ({"command": 5}, "command"),
])
def test_invalid_command(env, patch, field):
    assert scheduler.create({**COMMAND, **patch})["error_context"]["field"] == field


@pytest.mark.parametrize("patch,field", [
    ({"action": "format"}, "action"), ({"array": "sda"}, "array"), ({"array": "md0; rm"}, "array"), ({"array": None}, "array"),
])
def test_invalid_system_scrub(env, patch, field):
    assert scheduler.create({**SYSTEM, **patch})["error_context"]["field"] == field


def test_system_smart_and_reboot(env):
    smart = {**SYSTEM, "name": "smart", "action": "smart_test", "device": "sda", "test": "long"}
    assert scheduler.create(smart)["success"]
    assert scheduler.create({**smart, "name": "s2", "device": "/dev/sda"})["error_context"]["field"] == "device"
    assert scheduler.create({**smart, "name": "s3", "device": "nvme0n1", "test": "offline"})["error_context"]["field"] == "test"
    assert scheduler.create({**smart, "name": "s4", "device": "nvme0n1"})["success"]
    assert scheduler.create({"name": "reboot", "kind": "system", "action": "reboot", "schedule": {"type": "weekly", "weekday": 6, "hour": 5, "minute": 0}})["success"]


def test_default_timeouts_by_kind(env):
    assert scheduler.get_task(make(env))["timeout_minutes"] == 720
    assert scheduler.get_task(make(env, COMMAND))["timeout_minutes"] == 60
    assert scheduler.get_task(make(env, SYSTEM))["timeout_minutes"] == 10


def test_names_are_unique_case_insensitively(env):
    make(env)
    assert scheduler.create({**COMMAND, "name": "nightly COPY"})["error_code"] == "tasks.name_taken"


def test_too_many(env, monkeypatch):
    monkeypatch.setattr(scheduler, "MAX_TASKS", 1)
    make(env)
    assert scheduler.create({**COMMAND})["error_code"] == "tasks.too_many"


# --------------------------------------------------------------------------
# units + CRUD
# --------------------------------------------------------------------------


def unit(env, name):
    return (env.tmp / "units" / name).read_text()


def test_create_writes_both_units_and_enables_the_timer(env):
    task_id = make(env)
    svc, tim = scheduler.unit_names(task_id)
    service, timer = unit(env, svc), unit(env, tim)
    assert "Type=oneshot" in service and f"-m nas_monitor.task_runner {task_id}" in service and "TimeoutStartSec=infinity" in service
    assert "OnCalendar=*-*-* 02:30:00" in timer and "Persistent=true" in timer and "WantedBy=timers.target" in timer
    assert "daemon-reload" in env.words() and f"enable --now {tim}" in env.words()
    assert "Nightly" not in service + timer  # user text never reaches a unit file


def test_a_disabled_task_gets_units_but_an_inactive_timer(env):
    task_id = make(env, enabled=False)
    _, tim = scheduler.unit_names(task_id)
    assert f"disable --now {tim}" in env.words() and f"enable --now {tim}" not in env.words()
    assert scheduler.list_tasks()["tasks"][0]["next_run"] is None


def test_failed_enable_rolls_the_record_back(env):
    env.fail_enable = True
    r = scheduler.create(RSYNC)
    assert r["error_code"] == "tasks.systemd_failed" and scheduler._load() == []


def test_update_rewrites_the_timer_and_keeps_the_kind(env):
    task_id = make(env)
    r = scheduler.update(task_id, {"schedule": {"type": "hourly", "minute": 15}, "kind": "command", "source": "/srv/other"})
    assert r["success"]
    t = scheduler.get_task(task_id)
    assert t["kind"] == "rsync" and t["source"] == "/srv/other"
    assert "OnCalendar=*-*-* *:15:00" in unit(env, scheduler.unit_names(task_id)[1])
    assert t["created"]


def test_update_validates_and_keeps_a_task_unchanged_on_error(env):
    task_id = make(env)
    assert scheduler.update(task_id, {"dest": "/etc"})["error_code"] == "tasks.dest_protected"
    assert scheduler.get_task(task_id)["dest"] == "/srv/backup/data"
    assert scheduler.update("ffffffffffff", {})["error_code"] == "tasks.not_found"


def test_enable_and_disable(env):
    task_id = make(env)
    assert scheduler.set_enabled(task_id, False)["success"] and scheduler.get_task(task_id)["enabled"] is False
    assert scheduler.set_enabled(task_id, True)["success"] and scheduler.get_task(task_id)["enabled"] is True
    assert scheduler.set_enabled(task_id, "yes")["error_code"] == "tasks.invalid_value"
    assert scheduler.set_enabled("ffffffffffff", True)["error_code"] == "tasks.not_found"


def test_delete_removes_units_record_and_history(env):
    task_id = make(env)
    state_store.save(scheduler.run_file(task_id), {"runs": [{"status": "ok"}]})
    assert scheduler.delete(task_id)["success"]
    svc, tim = scheduler.unit_names(task_id)
    assert not (env.tmp / "units" / svc).exists() and not (env.tmp / "units" / tim).exists()
    assert scheduler._load() == [] and scheduler.load_runs(task_id) == []
    assert f"disable --now {tim}" in env.words() and f"stop {svc}" in env.words()
    assert scheduler.delete(task_id)["error_code"] == "tasks.not_found"


def test_listing_shows_state_next_run_and_last_run_without_output(env):
    task_id = make(env)
    state_store.save(scheduler.run_file(task_id), {"runs": [{"started": "a", "finished": "b", "status": "ok", "output": "secret-ish log"}]})
    row = scheduler.list_tasks()["tasks"][0]
    assert row["running"] is False and row["next_run"] == "Sat 2027-01-02 02:30:00 CET"
    assert row["last_run"]["status"] == "ok" and "output" not in row["last_run"]
    env.active = True
    assert scheduler.list_tasks()["tasks"][0]["running"] is True


def test_a_run_marked_running_without_a_live_service_is_interrupted(env):
    task_id = make(env)
    state_store.save(scheduler.run_file(task_id), {"runs": [{"started": "a", "status": "running", "output": ""}]})
    assert scheduler.list_tasks()["tasks"][0]["last_run"]["status"] == "interrupted"
    assert scheduler.history(task_id)["runs"][0]["status"] == "interrupted"
    env.active = True
    assert scheduler.list_tasks()["tasks"][0]["last_run"]["status"] == "running"


def test_history_is_newest_first_with_output(env):
    task_id = make(env)
    state_store.save(scheduler.run_file(task_id), {"runs": [{"status": "ok", "output": "one"}, {"status": "failed", "output": "two"}]})
    h = scheduler.history(task_id)
    assert [r["output"] for r in h["runs"]] == ["two", "one"] and h["name"] == "Nightly copy"
    assert scheduler.history("ffffffffffff")["error_code"] == "tasks.not_found"


def test_run_now_and_stop(env):
    task_id = make(env)
    svc, _ = scheduler.unit_names(task_id)
    assert scheduler.stop(task_id)["error_code"] == "tasks.not_running"
    assert scheduler.run_now(task_id)["success"] and f"start --no-block {svc}" in env.words()
    env.active = True
    assert scheduler.run_now(task_id)["error_code"] == "tasks.already_running"
    assert scheduler.stop(task_id)["success"] and f"stop {svc}" in env.words()
    for fn in (scheduler.run_now, scheduler.stop):
        assert fn("ffffffffffff")["error_code"] == "tasks.not_found"


# --------------------------------------------------------------------------
# remote-server section
# --------------------------------------------------------------------------


@pytest.fixture
def mount(env, monkeypatch):
    rec = {"id": "aabbccddeeff", "name": "backup box", "protocol": "smb", "host": "nasty", "remote_path": "backup",
           "mountpoint": "/mnt/nasty", "read_only": False, "auto": False, "smb_user": "t", "smb_domain": "", "smb_version": "auto"}
    state_store.save(remote_mounts.CONFIG_FILE, {"mounts": [rec]})
    return rec


REMOTE = {"mount_id": "aabbccddeeff", "mac": "AA-BB-CC-DD-EE-FF", "shutdown": False}


def test_remote_section_is_validated_and_normalised(env, mount):
    task_id = make(env, source="/srv/data", dest="/mnt/nasty/data", remote=REMOTE)
    remote = scheduler.get_task(task_id)["remote"]
    assert remote == {"mount_id": "aabbccddeeff", "mac": "aa:bb:cc:dd:ee:ff", "boot_timeout": 300, "shutdown": False}


@pytest.mark.parametrize("patch,code,field", [
    ({"mount_id": "000000000000"}, "tasks.remote_mount_missing", None), ({"mount_id": 5}, "tasks.remote_mount_missing", None),
    ({"mac": "nope"}, "tasks.invalid_value", "remote.mac"), ({"mac": "aa:bb:cc:dd:ee"}, "tasks.invalid_value", "remote.mac"),
    ({"boot_timeout": 5}, "tasks.invalid_value", "remote.boot_timeout"), ({"boot_timeout": 5000}, "tasks.invalid_value", "remote.boot_timeout"),
    ({"shutdown": "yes"}, "tasks.invalid_value", "remote.shutdown"),
    ({"shutdown": True, "ssh_user": "bad user"}, "tasks.invalid_value", "remote.ssh_user"),
    ({"shutdown": True, "ssh_user": "root", "ssh_port": 0}, "tasks.invalid_value", "remote.ssh_port"),
    ({"shutdown": True, "ssh_user": "root", "ssh_key_user": "a b"}, "tasks.invalid_value", "remote.ssh_key_user"),
])
def test_invalid_remote(env, mount, patch, code, field):
    r = scheduler.create({**RSYNC, "source": "/srv/data", "dest": "/mnt/nasty/d", "remote": {**REMOTE, **patch}})
    assert r["error_code"] == code
    if field:
        assert r["error_context"]["field"] == field


def test_shutdown_needs_a_user_and_uses_mount_defaults_for_sshfs(env, mount):
    r = scheduler.create({**RSYNC, "source": "/srv/data", "dest": "/mnt/nasty/d", "remote": {**REMOTE, "shutdown": True}})
    assert r["error_context"]["field"] == "remote.ssh_user"
    ok = scheduler.create({**RSYNC, "source": "/srv/data", "dest": "/mnt/nasty/d",
                           "remote": {**REMOTE, "shutdown": True, "ssh_user": "root", "ssh_port": 2200}})
    remote = scheduler.get_task(ok["id"])["remote"]
    assert remote["ssh_user"] == "root" and remote["ssh_port"] == 2200 and remote["ssh_key_user"] == "nas-sync"


def test_paths_must_touch_the_remote_mount(env, mount):
    r = scheduler.create({**RSYNC, "source": "/srv/data", "dest": "/srv/backup", "remote": REMOTE})
    assert r["error_code"] == "tasks.paths_outside_mount" and r["error_context"]["mountpoint"] == "/mnt/nasty"
    assert scheduler.create({**RSYNC, "source": "/mnt/nasty/x", "dest": "/srv/backup", "remote": REMOTE})["success"]  # pull direction


def test_remote_disabled_means_none(env, mount):
    task_id = make(env, remote={**REMOTE, "enabled": False})
    assert scheduler.get_task(task_id)["remote"] is None


def test_wake_test(env, monkeypatch):
    sent = []
    monkeypatch.setattr(scheduler.remote_power, "send_wol", lambda mac: sent.append(mac) or 3)
    assert scheduler.wake_test("AA:BB:CC:DD:EE:FF") == {"success": True, "sent": 3}
    assert sent == ["aa:bb:cc:dd:ee:ff"]
    assert scheduler.wake_test("zz")["error_code"] == "tasks.invalid_value"
    monkeypatch.setattr(scheduler.remote_power, "send_wol", lambda mac: (_ for _ in ()).throw(OSError("Network is unreachable")))
    assert scheduler.wake_test("aa:bb:cc:dd:ee:ff")["error_code"] == "tasks.wake_failed"


# --------------------------------------------------------------------------
# alerts
# --------------------------------------------------------------------------


def test_failed_tasks_feed_the_alert_check(env):
    from nas_monitor import alerts
    a, b, c = make(env), make(env, COMMAND), make(env, SYSTEM)
    state_store.save(scheduler.run_file(a), {"runs": [{"status": "ok"}, {"status": "failed", "reason": "rsync_failed"}]})
    state_store.save(scheduler.run_file(b), {"runs": [{"status": "failed"}, {"status": "ok"}]})  # recovered
    state_store.save(scheduler.run_file(c), {"runs": [{"status": "timeout"}]})
    scheduler.set_enabled(c, False)  # disabled tasks do not alert
    conds = alerts._check_tasks({}, {}, 0)
    assert [x["key"] for x in conds] == ["task_failed:Nightly copy"] and conds[0]["severity"] == "warning"
    assert alerts.CHECK_RULE["tasks"] == "system"
    assert [t["status"] for t in scheduler.failed_tasks()] == ["failed"]


def test_skipped_runs_do_not_alert(env):
    task_id = make(env)
    state_store.save(scheduler.run_file(task_id), {"runs": [{"status": "skipped"}]})
    assert scheduler.failed_tasks() == []


# --------------------------------------------------------------------------
# routes
# --------------------------------------------------------------------------


@pytest.fixture
def client(env):
    from nas_monitor import app as app_module
    return app_module.app.test_client()


def test_routes_full_cycle(client, env):
    from nas_monitor import oplog
    r = client.post("/api/tasks", json=RSYNC)
    assert r.status_code == 200
    task_id = r.get_json()["id"]
    listing = client.get("/api/tasks").get_json()
    assert [t["id"] for t in listing["tasks"]] == [task_id] and listing["remote_mounts"] == []
    assert client.put(f"/api/tasks/{task_id}", json={"name": "Renamed"}).status_code == 200
    assert client.post(f"/api/tasks/{task_id}/enabled", json={"enabled": False}).status_code == 200
    assert client.post(f"/api/tasks/{task_id}/enabled", json={"enabled": True}).status_code == 200
    assert client.post(f"/api/tasks/{task_id}/run").status_code == 200
    assert client.get(f"/api/tasks/{task_id}/history").get_json()["runs"] == []
    env.active = True
    assert client.post(f"/api/tasks/{task_id}/stop").status_code == 200
    assert client.delete(f"/api/tasks/{task_id}").status_code == 200
    actions = {e["action"] for e in oplog.list_events() if e["category"] == "tasks"}
    assert actions >= {"create", "update", "enable", "disable", "run", "stop", "delete"}


def test_route_errors(client, env):
    bad = client.post("/api/tasks", json={**RSYNC, "dest": "/etc"})
    assert bad.status_code == 400 and bad.get_json()["error_code"] == "tasks.dest_protected"
    assert client.get("/api/tasks/ffffffffffff/history").status_code == 400
    assert client.post("/api/tasks/ffffffffffff/run").status_code == 400
    assert client.post("/api/tasks/wake", json={"mac": "x"}).status_code == 400


def test_listing_offers_remote_mounts_without_secrets(client, env, mount):
    rows = client.get("/api/tasks").get_json()["remote_mounts"]
    assert rows[0]["id"] == "aabbccddeeff" and rows[0]["mountpoint"] == "/mnt/nasty"
    assert "smb_user" not in rows[0] and "password" not in str(rows[0])


def test_a_remote_mount_used_by_a_task_cannot_be_deleted(client, env, mount, monkeypatch):
    make(env, source="/srv/data", dest="/mnt/nasty/d", remote=REMOTE)
    monkeypatch.setattr(remote_mounts.system_tools, "run", lambda *a, **k: (0, "", ""))
    r = client.delete("/api/remote-mounts/aabbccddeeff")
    assert r.status_code == 400 and r.get_json()["error_code"] == "remote_mounts.used_by_tasks"
    assert r.get_json()["error_context"]["tasks"] == "Nightly copy"
    assert remote_mounts.get_mount("aabbccddeeff") is not None


# --------------------------------------------------------------------------
# one-off tasks
# --------------------------------------------------------------------------

import datetime as _dt


def _when(minutes):
    t = _dt.datetime.now() + _dt.timedelta(minutes=minutes)
    return {"type": "once", "date": t.strftime("%Y-%m-%d"), "hour": t.hour, "minute": t.minute}


def _once_task(**extra):
    return {"name": "jednorazowe", "kind": "command", "command": "true", "schedule": _when(120), **extra}


def test_once_calendar_string_is_an_absolute_date():
    assert scheduler.on_calendar({"type": "once", "date": "2027-03-05", "hour": 2, "minute": 7}) == "2027-03-05 02:07:00"


@pytest.mark.parametrize("bad", ["2027-02-30", "05-03-2027", "2027-3-5", "", None, 5, "2027-13-01"])
def test_once_date_must_be_a_real_iso_date(bad, env):
    res = scheduler.create(_once_task(schedule={"type": "once", "date": bad, "hour": 2, "minute": 0}))
    assert not res["success"] and res["error_code"] == "tasks.invalid_value"


def test_once_in_the_past_is_refused_while_enabled(env):
    past = _when(-120)
    res = scheduler.create(_once_task(schedule=past))
    assert not res["success"] and res["error_code"] == "tasks.once_in_past"
    assert scheduler.create(_once_task(schedule=past, enabled=False))["success"]


def test_once_is_created_with_a_dated_timer(env):
    res = scheduler.create(_once_task())
    assert res["success"]
    task = scheduler._load()[0]
    assert scheduler.timer_text(task).count("OnCalendar=" + scheduler.on_calendar(task["schedule"])) == 1


def test_finish_once_switches_off_only_when_due(env, monkeypatch):
    scheduler.create(_once_task())
    task_id = scheduler._load()[0]["id"]
    scheduler.finish_once(task_id)          # "run now" long before the set time
    assert scheduler.get_task(task_id)["enabled"] is True
    rec = scheduler.get_task(task_id)
    rec["schedule"] = _when(-5)
    state_store.save(scheduler.CONFIG_FILE, {"tasks": [rec]})
    scheduler.finish_once(task_id)
    assert scheduler.get_task(task_id)["enabled"] is False


def test_failure_of_a_spent_once_task_still_alerts(env):
    scheduler.create(_once_task(enabled=False, schedule=_when(-30)))
    task_id = scheduler._load()[0]["id"]
    state_store.save(scheduler.run_file(task_id), {"runs": [{"status": "failed", "reason": "command_failed", "output": ""}]})
    assert [f["name"] for f in scheduler.failed_tasks()] == ["jednorazowe"]
    scheduler.create({**_once_task(), "name": "zwykle", "schedule": {"type": "daily", "hour": 1, "minute": 0}, "enabled": False})
    other = [t for t in scheduler._load() if t["name"] == "zwykle"][0]["id"]
    state_store.save(scheduler.run_file(other), {"runs": [{"status": "failed", "reason": "x", "output": ""}]})
    assert [f["name"] for f in scheduler.failed_tasks()] == ["jednorazowe"]


# --------------------------------------------------------------------------
# a remote location that is only mounted for the run ("endpoint" mode)
# --------------------------------------------------------------------------

ENDPOINT = {"protocol": "smb", "host": "storage1", "remote_path": "backup", "smb_user": "jan", "smb_domain": "", "smb_version": "auto",
            "password": "s3cret"}
ENDPOINT_TASK = {"name": "From the box", "kind": "rsync", "source": "/dane", "dest": "/srv/local/dane", "delete": False, "excludes": [],
                 "schedule": {"type": "daily", "hour": 3, "minute": 0},
                 "remote": {"side": "source", "endpoint": ENDPOINT, "mac": "AA:BB:CC:DD:EE:FF", "boot_timeout": 120, "shutdown": True,
                            "ssh_user": "root", "ssh_port": 22, "ssh_key_user": "nas-sync"}}


def test_endpoint_task_is_saved_without_its_password(env):
    task_id = make(env, ENDPOINT_TASK)
    raw = open(os.path.join(state_store.STATE_DIR, scheduler.CONFIG_FILE)).read()
    assert "s3cret" not in raw
    rec = scheduler.get_task(task_id)
    assert rec["source"] == "/dane" and rec["dest"] == "/srv/local/dane" and rec["remote"]["side"] == "source"
    assert rec["remote"]["mac"] == "aa:bb:cc:dd:ee:ff" and "password" not in rec["remote"]["endpoint"]
    creds = open(remote_mounts._creds_path(f"task-{task_id}")).read()
    assert "password=s3cret" in creds and "username=jan" in creds
    assert oct(os.stat(remote_mounts._creds_path(f"task-{task_id}")).st_mode & 0o777) == "0o600"
    pub = [t for t in scheduler.list_tasks()["tasks"] if t["id"] == task_id][0]
    assert pub["remote"]["endpoint"]["password_set"] is True and "s3cret" not in str(pub)


def test_endpoint_password_is_kept_replaced_or_cleared_on_edit(env):
    task_id = make(env, ENDPOINT_TASK)
    key = remote_mounts._creds_path(f"task-{task_id}")
    no_pw = {**ENDPOINT_TASK["remote"], "endpoint": {k: v for k, v in ENDPOINT.items() if k != "password"}}
    assert scheduler.update(task_id, {"remote": no_pw})["success"]
    assert "password=s3cret" in open(key).read()
    assert scheduler.update(task_id, {"remote": {**no_pw, "endpoint": {**no_pw["endpoint"], "password": "new"}}})["success"]
    assert "password=new" in open(key).read()
    assert scheduler.update(task_id, {"remote": {**no_pw, "endpoint": {**no_pw["endpoint"], "clear_password": True}}})["success"]
    assert "password=\n" in open(key).read()
    guest = {**no_pw, "endpoint": {**no_pw["endpoint"], "smb_user": ""}}
    assert scheduler.update(task_id, {"remote": guest})["success"]
    assert not os.path.exists(key)


def test_deleting_the_task_removes_its_credentials(env):
    task_id = make(env, ENDPOINT_TASK)
    key = remote_mounts._creds_path(f"task-{task_id}")
    assert os.path.exists(key)
    assert scheduler.delete(task_id)["success"] and not os.path.exists(key)


def test_endpoint_needs_one_local_side(env):
    # the remote side holds a folder inside the share, the other side must be a real local path
    for bad in ({"dest": "relative/path"}, {"dest": "/etc/x"}, {"dest": "/"}):
        res = scheduler.create({**ENDPOINT_TASK, **bad})
        assert not res["success"], bad
    assert not scheduler.create({**ENDPOINT_TASK, "source": "/../x"})["success"]
    ok = scheduler.create({**ENDPOINT_TASK, "source": "", "name": "share root"})
    assert ok["success"] and scheduler.get_task(ok["id"])["source"] == ""


def test_endpoint_dest_side_and_protected_local_source(env):
    dest_side = {**ENDPOINT_TASK, "name": "to the box", "source": "/srv/local/dane", "dest": "/kopie",
                 "remote": {**ENDPOINT_TASK["remote"], "side": "dest"}}
    assert scheduler.create(dest_side)["success"]
    assert not scheduler.create({**dest_side, "name": "x", "source": "/"})["success"]


@pytest.mark.parametrize("patch", [
    {"side": "both"}, {"endpoint": {**ENDPOINT, "protocol": "ftp"}}, {"endpoint": {**ENDPOINT, "host": "bad host"}},
    {"endpoint": {**ENDPOINT, "remote_path": "../x"}}, {"endpoint": {**ENDPOINT, "password": "a\nb"}}, {"mac": "zz"},
])
def test_endpoint_validation(env, patch):
    res = scheduler.create({**ENDPOINT_TASK, "remote": {**ENDPOINT_TASK["remote"], **patch}})
    assert not res["success"] and res["error_code"] == "tasks.invalid_value" or res.get("error_code", "").startswith("remote_mounts.")


def test_mac_is_optional_and_means_no_wake_and_no_shutdown(env):
    task_id = make(env, {**ENDPOINT_TASK, "remote": {**ENDPOINT_TASK["remote"], "mac": ""}})
    remote = scheduler.get_task(task_id)["remote"]
    assert remote["mac"] == "" and remote["shutdown"] is False and "ssh_user" not in remote


def test_nfs_and_sshfs_endpoints(env):
    nfs = {**ENDPOINT_TASK, "name": "nfs", "remote": {**ENDPOINT_TASK["remote"], "endpoint": {"protocol": "nfs", "host": "h1", "remote_path": "/srv/x"}}}
    assert scheduler.create(nfs)["success"]
    ssh = {**ENDPOINT_TASK, "name": "ssh", "remote": {**ENDPOINT_TASK["remote"], "endpoint": {
        "protocol": "sshfs", "host": "h2", "remote_path": "/home/u", "ssh_user": "u", "ssh_port": 2222}}}
    r = scheduler.create(ssh)
    assert r["success"] and scheduler.get_task(r["id"])["remote"]["endpoint"]["ssh_port"] == 2222


# --------------------------------------------------------------------------
# live output
# --------------------------------------------------------------------------


def test_live_output_reads_from_an_offset(env):
    task_id = make(env, COMMAND)
    with open(scheduler.live_path(task_id), "w") as fh:
        fh.write("first\nsecond\n")
    a = scheduler.live_output(task_id, 0)
    assert a["success"] and a["text"] == "first\nsecond\n" and a["offset"] == 13 and a["reset"] is False and a["running"] is False
    with open(scheduler.live_path(task_id), "a") as fh:
        fh.write("third\n")
    b = scheduler.live_output(task_id, a["offset"])
    assert b["text"] == "third\n" and b["offset"] == 19
    c = scheduler.live_output(task_id, 999)          # file was replaced by a shorter one
    assert c["reset"] is True and c["text"].startswith("first")
    assert scheduler.live_output(task_id, "junk")["text"].startswith("first")


def test_live_output_without_a_file_and_unknown_task(env):
    task_id = make(env, COMMAND)
    res = scheduler.live_output(task_id, 0)
    assert res["success"] and res["text"] == "" and res["offset"] == 0
    assert scheduler.live_output("ffffffffffff")["error_code"] == "tasks.not_found"


def test_live_endpoint(env):
    from nas_monitor import app as A
    task_id = make(env, COMMAND)
    open(scheduler.live_path(task_id), "w").write("hello\n")
    env.active = True
    client = A.app.test_client()
    data = client.get(f"/api/tasks/{task_id}/live?offset=0").get_json()
    assert data["text"] == "hello\n" and data["running"] is True
    assert client.get("/api/tasks/ffffffffffff/live").status_code == 404
