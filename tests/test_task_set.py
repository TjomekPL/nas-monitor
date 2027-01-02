"""Tasks that copy many shares of one server ("rsync_set") and the on-demand
checksum verification of copy tasks."""
from __future__ import annotations

import json
import os
import time

import pytest

from nas_monitor import remote_mounts, scheduler, state_store, task_runner
from tests.test_scheduler import Systemctl
from tests.test_task_runner import Remote, add, fake_rsync_binary, last_run, run_remote

ENDPOINT = {"protocol": "smb", "host": "storage1", "smb_user": "jan", "smb_domain": "", "smb_version": "auto", "password": "s3cret"}


def item(share, local, **over):
    return {"remote_path": share, "subpath": "", "local": local, "delete": False, "enabled": True, "excludes": [], **over}


def set_task(**over):
    return {"name": "Whole server", "kind": "rsync_set", "schedule": {"type": "daily", "hour": 3, "minute": 0},
            "remote": {"side": "source", "endpoint": dict(ENDPOINT), "mac": "AA:BB:CC:DD:EE:FF", "boot_timeout": 120, "shutdown": True,
                       "ssh_user": "root", "ssh_port": 22, "ssh_key_user": "nas-sync"},
            "items": [item("movies", "/srv/kopie/movies"), item("music", "/srv/kopie/music")], **over}


@pytest.fixture
def sched(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, "STATE_DIR", str(tmp_path / "state"))
    os.makedirs(state_store.STATE_DIR, exist_ok=True)
    monkeypatch.setattr(scheduler, "UNIT_DIR", str(tmp_path / "units"))
    monkeypatch.setattr(scheduler, "LIVE_DIR", str(tmp_path))
    ctl = Systemctl()
    monkeypatch.setattr(scheduler.system_tools, "run", ctl.run)
    ctl.tmp = tmp_path
    return ctl


# ---------------------------------------------------------------- validation / CRUD

def test_a_set_is_saved_without_password_and_without_a_single_share_in_the_endpoint(sched):
    res = scheduler.create(set_task())
    assert res["success"], res
    rec = scheduler.get_task(res["id"])
    assert "s3cret" not in open(os.path.join(state_store.STATE_DIR, scheduler.CONFIG_FILE)).read()
    assert "remote_path" not in rec["remote"]["endpoint"] and rec["remote"]["mac"] == "aa:bb:cc:dd:ee:ff"
    assert [i["remote_path"] for i in rec["items"]] == ["movies", "music"] and all(len(i["id"]) == 8 for i in rec["items"])
    assert rec["stop_on_error"] is False
    assert os.path.exists(remote_mounts._creds_path(f"task-{res['id']}"))
    pub = scheduler.list_tasks()["tasks"][0]
    assert pub["remote"]["endpoint"]["password_set"] is True and "s3cret" not in json.dumps(pub)
    assert scheduler.delete(res["id"])["success"] and not os.path.exists(remote_mounts._creds_path(f"task-{res['id']}"))


def test_item_ids_stay_stable_when_the_task_is_edited(sched):
    task_id = scheduler.create(set_task())["id"]
    rec = scheduler.get_task(task_id)
    edited = {**set_task(), "items": [{**rec["items"][0], "delete": True}, item("photos", "/srv/kopie/photos")]}
    edited["remote"] = {**edited["remote"], "endpoint": {k: v for k, v in ENDPOINT.items() if k != "password"}}
    assert scheduler.update(task_id, edited)["success"]
    new = scheduler.get_task(task_id)["items"]
    assert new[0]["id"] == rec["items"][0]["id"] and new[0]["delete"] is True and new[1]["remote_path"] == "photos"
    assert remote_mounts._read_creds_password(f"task-{task_id}") == "s3cret"    # kept when no new password is sent


@pytest.mark.parametrize("patch", [
    {"items": []},
    {"items": "x"},
    {"items": [item("movies", "/srv/a")] * 2},                                   # same share twice
    {"items": [item("movies", "/srv/a"), item("music", "/srv/a")]},              # same local folder twice
    {"items": [item("movies", "relative")]},
    {"items": [item("movies", "/etc/x")]},                                       # a system folder as destination
    {"items": [item("../x", "/srv/a")]},
    {"items": [item("movies", "/srv/a", excludes="x")]},
    {"items": [item("movies", "/srv/a", delete="yes")]},
    {"items": [item("movies", "/srv/a", subpath="../x")]},
    {"items": [item("m%d" % n, "/srv/a%d" % n) for n in range(41)]},             # too many
    {"stop_on_error": "yes"},
])
def test_set_validation(sched, patch):
    assert not scheduler.create(set_task(**patch))["success"]


def test_set_needs_a_server_and_a_side(sched):
    bad_side = set_task()
    bad_side["remote"]["side"] = "both"
    assert not scheduler.create(bad_side)["success"]
    no_remote = set_task()
    del no_remote["remote"]
    assert not scheduler.create(no_remote)["success"]


def test_destination_side_protects_the_local_source_only_against_root(sched):
    t = set_task(items=[item("backup1", "/srv/dane")])
    t["remote"]["side"] = "dest"
    assert scheduler.create(t)["success"]
    t2 = set_task(items=[item("backup1", "/")])
    t2["remote"]["side"] = "dest"
    assert not scheduler.create({**t2, "name": "other"})["success"]


# ---------------------------------------------------------------- verification request

def test_verify_writes_a_private_request_and_starts_the_service(sched):
    task_id = scheduler.create(set_task())["id"]
    share = scheduler.get_task(task_id)["items"][1]["id"]
    assert scheduler.verify(task_id, "check", share)["success"]
    path = scheduler.request_path(task_id)
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"
    assert ["start", "--no-block", f"nas-monitor-task-{task_id}.service"] in [c[1:] for c in sched.calls]
    assert scheduler.take_request(task_id) == {"mode": "check", "item": share}
    assert not os.path.exists(path) and scheduler.take_request(task_id) is None          # consumed once


def test_verify_refuses_bad_input(sched):
    task_id = scheduler.create(set_task())["id"]
    assert not scheduler.verify(task_id, "wipe")["success"]
    assert not scheduler.verify(task_id, "check", "deadbeef")["success"]
    assert not scheduler.verify("nonexistent0", "check")["success"]
    cmd = scheduler.create({"name": "c", "kind": "command", "command": "true", "schedule": {"type": "daily", "hour": 1, "minute": 0}})["id"]
    assert scheduler.verify(cmd, "check")["error_code"] == "tasks.verify_unsupported"
    sched.active = True
    assert scheduler.verify(task_id, "check")["error_code"] == "tasks.already_running"


def test_an_old_request_is_ignored(sched):
    task_id = scheduler.create(set_task())["id"]
    with open(scheduler.request_path(task_id), "w") as fh:
        json.dump({"mode": "repair", "item": None, "ts": time.time() - 3600}, fh)
    assert scheduler.take_request(task_id) is None and not os.path.exists(scheduler.request_path(task_id))
    with open(scheduler.request_path(task_id), "w") as fh:
        fh.write("not json")
    assert scheduler.take_request(task_id) is None


# ---------------------------------------------------------------- the runner

@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, "STATE_DIR", str(tmp_path / "state"))
    os.makedirs(state_store.STATE_DIR, exist_ok=True)
    monkeypatch.setattr(task_runner, "LOCK_DIR", str(tmp_path))
    monkeypatch.setattr(scheduler, "UNIT_DIR", str(tmp_path / "units"))
    monkeypatch.setattr(scheduler, "LIVE_DIR", str(tmp_path))
    monkeypatch.setattr(scheduler.system_tools, "run", lambda *a, **k: (0, "", ""))
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.txt").write_text("hello")
    monkeypatch.setattr(remote_mounts, "RUN_MOUNT_DIR", str(tmp_path / "run"))
    return tmp_path


def stored_set(env, **over):
    rec = set_task(**over)
    rec["remote"] = {**rec["remote"], "endpoint": {k: v for k, v in ENDPOINT.items() if k != "password"}, "mac": "aa:bb:cc:dd:ee:ff"}
    for n, it in enumerate(rec["items"]):
        it.setdefault("id", f"{n:08x}")
        it["local"] = str(env / "local" / it["remote_path"]) if it["local"].startswith("/srv/kopie") else it["local"]
    rec.setdefault("stop_on_error", False)
    return add(rec)


def test_all_shares_are_copied_server_woken_and_shut_down_once(env, monkeypatch):
    r = Remote(monkeypatch, up=False, ready_after=2)
    seen = []
    monkeypatch.setattr(task_runner, "do_rsync", lambda t, log, d: seen.append((t["source"], t["dest"])) or r.events.append("rsync"))
    task_id = stored_set(env)
    assert run_remote(task_id) == 0
    assert r.events == ["wol:aa:bb:cc:dd:ee:ff", "mount", "rsync", "unmount", "mount", "rsync", "unmount", "shutdown:root@storage1:22:/k"]
    assert seen == [(f"{env}/run/task-{task_id}-1", str(env / "local/movies")), (f"{env}/run/task-{task_id}-2", str(env / "local/music"))]
    run = last_run(task_id)
    assert run["status"] == "ok" and [i["status"] for i in run["items"]] == ["ok", "ok"] and "=== [2/2] music ===" in run["output"]


def test_a_failing_share_does_not_stop_the_others(env, monkeypatch):
    r = Remote(monkeypatch, up=True)
    calls = []

    def rsync(task, log, deadline):
        calls.append(task["source"])
        if task["source"].endswith("-1"):
            raise task_runner.StepFailed("rsync_failed")

    monkeypatch.setattr(task_runner, "do_rsync", rsync)
    task_id = stored_set(env, items=[item("movies", "/srv/kopie/movies"), item("music", "/srv/kopie/music")])
    assert run_remote(task_id) == 1
    run = last_run(task_id)
    assert len(calls) == 2 and run["status"] == "failed" and run["reason"] == "items_failed"
    assert [(i["status"], i["reason"]) for i in run["items"]] == [("failed", "rsync_failed"), ("ok", "")]
    assert r.events.count("unmount") == 2                                        # every share was unmounted
    assert scheduler.failed_tasks()[0]["reason"] == "items_failed"               # the alert sees it


def test_stop_on_error_skips_the_rest(env, monkeypatch):
    Remote(monkeypatch, up=True)
    monkeypatch.setattr(task_runner, "do_rsync", lambda t, log, d: (_ for _ in ()).throw(task_runner.StepFailed("rsync_failed")))
    task_id = stored_set(env, stop_on_error=True)
    assert run_remote(task_id) == 1
    assert [i["status"] for i in last_run(task_id)["items"]] == ["failed", "skipped"]


def test_a_mount_failure_of_one_share_is_an_item_failure(env, monkeypatch):
    r = Remote(monkeypatch, up=True)
    mounts = iter([False, True])

    def temp_mount(m):
        return r.mount(m["id"]) if next(mounts) else {"success": False, "error_code": "remote_mounts.mount_failed", "error_context": {"detail": "no such share"}}

    monkeypatch.setattr(remote_mounts, "temp_mount", lambda m: temp_mount(m))
    monkeypatch.setattr(task_runner, "do_rsync", lambda t, log, d: r.events.append("rsync"))
    task_id = stored_set(env)
    assert run_remote(task_id) == 1
    run = last_run(task_id)
    assert [(i["status"], i["reason"]) for i in run["items"]] == [("failed", "mount_failed"), ("ok", "")] and r.events.count("rsync") == 1


def test_disabled_items_are_left_out(env, monkeypatch):
    r = Remote(monkeypatch, up=True)
    monkeypatch.setattr(task_runner, "do_rsync", lambda t, log, d: r.events.append("rsync"))
    task_id = stored_set(env, items=[item("movies", "/srv/kopie/movies", enabled=False), item("music", "/srv/kopie/music")])
    assert run_remote(task_id) == 0
    assert [i["name"] for i in last_run(task_id)["items"]] == ["music"] and r.events.count("rsync") == 1


def test_a_host_that_never_wakes_fails_the_whole_task(env, monkeypatch):
    r = Remote(monkeypatch, up=False, ready_after=10**6)
    task_id = stored_set(env)
    assert run_remote(task_id) == 1
    run = last_run(task_id)
    assert run["reason"] == "wake_timeout" and "items" not in run and "mount" not in r.events


def test_timeout_ends_the_loop_and_the_rest_is_not_run(env, monkeypatch):
    r = Remote(monkeypatch, up=True)

    def rsync(task, log, deadline):
        raise task_runner.StepFailed("timeout")

    monkeypatch.setattr(task_runner, "do_rsync", rsync)
    task_id = stored_set(env)
    assert run_remote(task_id) == 1
    run = last_run(task_id)
    assert run["status"] == "timeout" and [i["status"] for i in run["items"]] == ["failed", "skipped"]
    assert r.events.count("unmount") == 1


def test_stopping_the_service_unmounts_and_shuts_down(env, monkeypatch):
    r = Remote(monkeypatch, up=False, ready_after=1)

    def rsync(task, log, deadline):
        raise task_runner.Aborted()

    monkeypatch.setattr(task_runner, "do_rsync", rsync)
    task_id = stored_set(env)
    run_remote(task_id)
    run = last_run(task_id)
    assert run["reason"] == "aborted" and [i["status"] for i in run["items"]] == ["failed", "skipped"]
    assert r.events[-2:] == ["unmount", "shutdown:root@storage1:22:/k"]


def test_a_busy_unmount_fails_that_share_and_blocks_the_shutdown(env, monkeypatch):
    r = Remote(monkeypatch, up=False, ready_after=1, unmount_ok=False)
    monkeypatch.setattr(task_runner, "do_rsync", lambda t, log, d: r.events.append("rsync"))
    task_id = stored_set(env)
    assert run_remote(task_id) == 1
    run = last_run(task_id)
    assert run["items"][0]["reason"] == "unmount_failed" and not any(e.startswith("shutdown") for e in r.events)


# ---------------------------------------------------------------- verification in the runner

def test_verify_command_is_a_dry_run_with_checksums_and_repair_is_not(env, monkeypatch):
    calls = fake_rsync_binary(env, monkeypatch)
    task = {"source": str(env / "src"), "dest": str(env / "dst"), "delete": True, "excludes": ["*.tmp"]}
    check = task_runner.verify_command(task, repair=False)
    assert "--checksum" in check and "--dry-run" in check and "--delete" in check and "--exclude=*.tmp" in check
    repair = task_runner.verify_command(task, repair=True)
    assert "--checksum" in repair and "--dry-run" not in repair and "--delete" not in repair
    assert calls is not None


def fake_itemize_rsync(tmp_path, monkeypatch, lines, code=0):
    import stat
    script = tmp_path / "fake-rsync"
    body = "".join(f"echo '{l}'\n" for l in lines)
    script.write_text(f"#!/bin/bash\necho \"ARGS: $@\" >> {tmp_path}/rsync-calls\n{body}exit {code}\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    real = task_runner.system_tools.find_binary
    monkeypatch.setattr(task_runner.system_tools, "find_binary", lambda n: str(script) if n == "rsync" else real(n))


def single_task(env, **over):
    (env / "dst").mkdir(exist_ok=True)
    return add({"name": "s", "kind": "rsync", "source": str(env / "src"), "dest": str(env / "dst"), "delete": False, "excludes": [], **over})


def start_request(task_id, mode, item=None):
    with open(scheduler.request_path(task_id), "w") as fh:
        json.dump({"mode": mode, "item": item, "ts": time.time()}, fh)


def test_check_reports_differences_and_fails_the_run(env, monkeypatch):
    fake_itemize_rsync(env, monkeypatch, [">fc.t...... a.txt", ">f+++++++++ new.txt", "Number of files: 2"])
    task_id = single_task(env)
    start_request(task_id, "check")
    assert task_runner.run_task(task_id) == 1
    run = last_run(task_id)
    assert run["mode"] == "check" and run["status"] == "failed" and run["reason"] == "verify_differences"
    assert "2 file(s) differ" in run["output"] and "a.txt" in run["output"]


def test_check_without_differences_is_ok_and_does_not_end_a_once_task(env, monkeypatch):
    fake_itemize_rsync(env, monkeypatch, ["Number of files: 1"])
    t = time.localtime(time.time() + 86400)
    task_id = single_task(env, schedule={"type": "once", "date": time.strftime("%Y-%m-%d", t), "hour": t.tm_hour, "minute": t.tm_min})
    start_request(task_id, "check")
    assert task_runner.run_task(task_id) == 0
    assert last_run(task_id)["status"] == "ok" and "identical" in last_run(task_id)["output"]
    assert scheduler.get_task(task_id)["enabled"] is True


def test_repair_copies_then_compares_again(env, monkeypatch):
    fake_itemize_rsync(env, monkeypatch, [">fc.t...... a.txt"])          # still differs after the repair
    task_id = single_task(env)
    start_request(task_id, "repair")
    assert task_runner.run_task(task_id) == 1
    calls = (env / "rsync-calls").read_text().splitlines()
    assert len(calls) == 2 and "--dry-run" not in calls[0] and "--dry-run" in calls[1]
    assert last_run(task_id)["mode"] == "repair" and last_run(task_id)["reason"] == "verify_differences"


def test_a_normal_start_never_verifies(env, monkeypatch):
    calls = fake_rsync_binary(env, monkeypatch)
    task_id = single_task(env)
    assert task_runner.run_task(task_id) == 0
    assert "--checksum" not in calls.read_text() and "mode" not in last_run(task_id)


def test_verify_of_a_set_can_target_one_share(env, monkeypatch):
    r = Remote(monkeypatch, up=True)
    seen = []
    monkeypatch.setattr(task_runner, "do_verify", lambda work, log, deadline, repair: seen.append((work["source"], repair)) or 0)
    task_id = stored_set(env)
    start_request(task_id, "check", "00000001")
    assert run_remote(task_id) == 0
    assert seen == [(f"{env}/run/task-{task_id}-1", False)] and [i["name"] for i in last_run(task_id)["items"]] == ["music"]
    assert r.events.count("unmount") == 1


# ---------------------------------------------------------------- a moved mount point

def test_tasks_follow_a_renamed_mount_point(sched):
    single = scheduler.create({"name": "copy", "kind": "rsync", "source": "/srv/remote/old/films", "dest": "/srv/kopie/films", "delete": False,
                               "excludes": [], "schedule": {"type": "daily", "hour": 3, "minute": 0}})
    other = scheduler.create({"name": "elsewhere", "kind": "rsync", "source": "/srv/data", "dest": "/srv/remote/oldish/x", "delete": False,
                              "excludes": [], "schedule": {"type": "daily", "hour": 4, "minute": 0}})
    many = scheduler.create(set_task(items=[item("movies", "/srv/remote/old"), item("music", "/srv/remote/old/music"), item("docs", "/srv/docs")]))
    assert scheduler.rebase_paths("/srv/remote/old", "/srv/remote/new") == ["copy", "Whole server"]
    assert scheduler.get_task(single["id"])["source"] == "/srv/remote/new/films"
    assert scheduler.get_task(other["id"])["dest"] == "/srv/remote/oldish/x"          # a longer name is not "inside"
    assert [i["local"] for i in scheduler.get_task(many["id"])["items"]] == ["/srv/remote/new", "/srv/remote/new/music", "/srv/docs"]
    assert scheduler.rebase_paths("/srv/remote/old", "/srv/remote/new") == []          # nothing left to move


def test_editing_a_mount_moves_the_task_paths_and_reports_them(sched, monkeypatch):
    from nas_monitor import app as app_module
    scheduler.create({"name": "copy", "kind": "rsync", "source": "/srv/remote/old/films", "dest": "/srv/kopie/films", "delete": False,
                      "excludes": [], "schedule": {"type": "daily", "hour": 3, "minute": 0}})
    state = {"mountpoint": "/srv/remote/old"}

    def update(mount_id, data):
        state["mountpoint"] = "/srv/remote/new"
        return {"success": True, "mounted": False}

    monkeypatch.setattr(remote_mounts, "get_mount", lambda mid: {"id": mid, "name": "disk", "mountpoint": state["mountpoint"]})
    monkeypatch.setattr(remote_mounts, "is_mounted", lambda m: False)
    monkeypatch.setattr(remote_mounts, "update", update)
    body = app_module.app.test_client().put("/api/remote-mounts/abc", json={}).get_json()
    assert body["tasks_updated"] == ["copy"]
    assert scheduler.list_tasks()["tasks"][0]["source"] == "/srv/remote/new/films"
