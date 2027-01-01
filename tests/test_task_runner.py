"""The runner (what a timer actually starts) and the building blocks for
waking / probing / shutting down another machine."""
from __future__ import annotations

import fcntl
import os
import stat

import pytest

from nas_monitor import remote_mounts, remote_power, scheduler, state_store, task_runner

REMOTE_MOUNT = {"id": "aabbccddeeff", "name": "backup box", "protocol": "smb", "host": "nasty", "remote_path": "backup",
                "mountpoint": "/mnt/nasty", "read_only": False, "auto": False, "smb_user": "t", "smb_domain": "", "smb_version": "auto"}


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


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
    return tmp_path


def add(task: dict) -> str:
    rec = {"id": "0123456789ab", "enabled": True, "created": "x", "timeout_minutes": 5,
           "schedule": {"type": "daily", "hour": 1, "minute": 0}, **task}
    existing = scheduler._load()
    state_store.save(scheduler.CONFIG_FILE, {"tasks": existing + [rec]})
    return rec["id"]


def last_run(task_id):
    return scheduler.load_runs(task_id)[-1]


def fake_rsync_binary(tmp_path, monkeypatch, exit_code=0):
    """A stand-in `rsync` that records its arguments and copies with cp."""
    script = tmp_path / "fake-rsync"
    script.write_text(
        "#!/bin/bash\n"
        f"echo \"ARGS: $@\" >> {tmp_path}/rsync-calls\n"
        "echo 'Number of files: 1'\n"
        f"exit {exit_code}\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    real = task_runner.system_tools.find_binary
    monkeypatch.setattr(task_runner.system_tools, "find_binary", lambda n: str(script) if n == "rsync" else real(n))
    return tmp_path / "rsync-calls"


# --------------------------------------------------------------------------
# command / locking / history
# --------------------------------------------------------------------------


def test_command_success_is_recorded_with_output(env):
    task_id = add({"name": "c", "kind": "command", "command": "echo hello-from-task"})
    assert task_runner.run_task(task_id) == 0
    run = last_run(task_id)
    assert run["status"] == "ok" and run["reason"] == "" and "hello-from-task" in run["output"] and run["finished"]


def test_command_failure(env):
    task_id = add({"name": "c", "kind": "command", "command": "echo boom; exit 3"})
    assert task_runner.run_task(task_id) == 1
    run = last_run(task_id)
    assert run["status"] == "failed" and run["reason"] == "command_failed" and "exited with code 3" in run["output"]


def test_command_timeout_kills_the_process(env):
    task_id = add({"name": "c", "kind": "command", "command": "sleep 30", "timeout_minutes": 0.02})
    assert task_runner.run_task(task_id) == 1
    run = last_run(task_id)
    assert run["status"] == "timeout" and run["reason"] == "timeout"


def test_a_running_marker_is_replaced_not_duplicated(env):
    task_id = add({"name": "c", "kind": "command", "command": "true"})
    state_store.save(scheduler.run_file(task_id), {"runs": [{"started": "old", "status": "running", "output": ""}]})
    task_runner.run_task(task_id)
    assert [r["status"] for r in scheduler.load_runs(task_id)] == ["ok"]


def test_history_is_capped(env):
    task_id = add({"name": "c", "kind": "command", "command": "true"})
    state_store.save(scheduler.run_file(task_id), {"runs": [{"status": "ok", "n": i} for i in range(scheduler.MAX_RUNS)]})
    task_runner.run_task(task_id)
    runs = scheduler.load_runs(task_id)
    assert len(runs) == scheduler.MAX_RUNS and runs[0]["n"] == 1 and "n" not in runs[-1]


def test_a_second_start_while_running_is_skipped(env):
    task_id = add({"name": "c", "kind": "command", "command": "echo should-not-run"})
    fd = os.open(os.path.join(str(env), f"nas-monitor-task-{task_id}.lock"), os.O_RDWR | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        assert task_runner.run_task(task_id) == 0
    finally:
        os.close(fd)
    run = last_run(task_id)
    assert run["status"] == "skipped" and run["reason"] == "already_running" and "should-not-run" not in run["output"]


def test_unknown_task_and_argument_check(env, capsys):
    assert task_runner.run_task("ffffffffffff") == 1
    assert task_runner.main([]) == 2 and task_runner.main(["../etc"]) == 2 and task_runner.main(["a", "b"]) == 2


def test_the_output_tail_is_bounded(env):
    task_id = add({"name": "c", "kind": "command", "command": "for i in $(seq 1 5000); do echo line-$i-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx; done"})
    task_runner.run_task(task_id)
    out = last_run(task_id)["output"]
    assert len(out) <= scheduler.OUTPUT_TAIL_CHARS and "line-5000" in out and "line-1-" not in out


def test_unexpected_exception_still_leaves_a_verdict(env, monkeypatch):
    task_id = add({"name": "c", "kind": "command", "command": "true"})
    monkeypatch.setattr(task_runner, "do_command", lambda *a: (_ for _ in ()).throw(RuntimeError("bug")))
    assert task_runner.run_task(task_id) == 1
    run = last_run(task_id)
    assert run["status"] == "failed" and run["reason"] == "internal_error" and "bug" in run["output"]


# --------------------------------------------------------------------------
# rsync
# --------------------------------------------------------------------------


def rsync_task(env, **extra):
    return add({"name": "r", "kind": "rsync", "source": str(env / "src"), "dest": str(env / "dst"),
                "delete": False, "excludes": [], "remote": None, **extra})


def test_rsync_command_line(env, monkeypatch):
    calls = fake_rsync_binary(env, monkeypatch)
    task_id = rsync_task(env, delete=True, excludes=["*.tmp", "cache/"])
    assert task_runner.run_task(task_id) == 0
    args = calls.read_text()
    assert "-aH --numeric-ids --partial" in args and "--delete" in args and "--exclude=*.tmp" in args and "--exclude=cache/" in args
    assert args.strip().endswith(f"-- {env}/src/ {env}/dst/")
    assert (env / "dst").is_dir() and last_run(task_id)["status"] == "ok"


def test_no_delete_flag_unless_asked(env, monkeypatch):
    calls = fake_rsync_binary(env, monkeypatch)
    task_runner.run_task(rsync_task(env))
    assert "--delete" not in calls.read_text()


def test_rsync_into_smb_uses_permission_free_flags(env, monkeypatch):
    calls = fake_rsync_binary(env, monkeypatch)
    state_store.save(remote_mounts.CONFIG_FILE, {"mounts": [{**REMOTE_MOUNT, "mountpoint": str(env / "dst")}]})
    monkeypatch.setattr(remote_mounts, "is_mounted", lambda m: True)
    task_runner.run_task(rsync_task(env))
    args = calls.read_text()
    assert "--no-perms" in args and "--no-owner" in args and "-aH" not in args


@pytest.mark.parametrize("code,status,reason", [(0, "ok", ""), (24, "ok", ""), (23, "failed", "rsync_failed"), (12, "failed", "rsync_failed")])
def test_rsync_exit_codes(env, monkeypatch, code, status, reason):
    fake_rsync_binary(env, monkeypatch, exit_code=code)
    task_id = rsync_task(env)
    task_runner.run_task(task_id)
    run = last_run(task_id)
    assert (run["status"], run["reason"]) == (status, reason)


def test_missing_source_is_refused(env, monkeypatch):
    calls = fake_rsync_binary(env, monkeypatch)
    task_id = add({"name": "r", "kind": "rsync", "source": str(env / "nope"), "dest": str(env / "dst"), "delete": False, "excludes": [], "remote": None})
    assert task_runner.run_task(task_id) == 1
    assert last_run(task_id)["reason"] == "source_missing" and not calls.exists()


def test_mirroring_an_empty_source_is_refused(env, monkeypatch):
    calls = fake_rsync_binary(env, monkeypatch)
    (env / "empty").mkdir()
    (env / "dst").mkdir()
    (env / "dst" / "precious").write_text("keep me")
    task_id = add({"name": "r", "kind": "rsync", "source": str(env / "empty"), "dest": str(env / "dst"), "delete": True, "excludes": [], "remote": None})
    assert task_runner.run_task(task_id) == 1
    assert last_run(task_id)["reason"] == "source_empty" and not calls.exists() and (env / "dst" / "precious").exists()


def test_an_empty_source_without_delete_is_fine(env, monkeypatch):
    fake_rsync_binary(env, monkeypatch)
    (env / "empty").mkdir()
    task_id = add({"name": "r", "kind": "rsync", "source": str(env / "empty"), "dest": str(env / "dst"), "delete": False, "excludes": [], "remote": None})
    assert task_runner.run_task(task_id) == 0


def test_a_path_on_an_unmounted_remote_mount_is_refused(env, monkeypatch):
    """The dangerous case: the mount point is just an empty local directory."""
    calls = fake_rsync_binary(env, monkeypatch)
    (env / "mnt-remote").mkdir()
    state_store.save(remote_mounts.CONFIG_FILE, {"mounts": [{**REMOTE_MOUNT, "mountpoint": str(env / "mnt-remote")}]})
    monkeypatch.setattr(remote_mounts, "is_mounted", lambda m: False)
    for src, dst in ((str(env / "src"), str(env / "mnt-remote" / "d")), (str(env / "mnt-remote"), str(env / "dst"))):
        task_id = add({"name": f"r{src[-4:]}", "id": "0123456789ab" if src.endswith("src") else "ba9876543210", "kind": "rsync",
                       "source": src, "dest": dst, "delete": True, "excludes": [], "remote": None})
        assert task_runner.run_task(task_id) == 1
        assert last_run(task_id)["reason"] == "mount_missing"
    assert not calls.exists()


# --------------------------------------------------------------------------
# the remote-server routine
# --------------------------------------------------------------------------


class Remote:
    """Fakes for the network and the mount; records the order of events."""

    def __init__(self, monkeypatch, up=False, ready_after=0, shutdown_ok=True, goes_down=True, mount_ok=True, unmount_ok=True, key=True):
        self.events: list[str] = []
        self.commands: list[str] = []
        self.up, self.ready_after, self.rounds = up, ready_after, 0
        self.shutdown_ok, self.goes_down, self.mount_ok, self.unmount_ok = shutdown_ok, goes_down, mount_ok, unmount_ok
        self.mounted = False
        self.shut = False
        monkeypatch.setattr(remote_power, "send_wol", lambda mac: self.events.append(f"wol:{mac}") or 2)
        monkeypatch.setattr(remote_power, "host_up", self.host_up)
        monkeypatch.setattr(remote_power, "services_ready", self.services_ready)
        monkeypatch.setattr(remote_power, "ssh_shutdown", self.ssh_shutdown)
        monkeypatch.setattr(remote_mounts, "mount", self.mount)
        monkeypatch.setattr(remote_mounts, "unmount", self.unmount)
        monkeypatch.setattr(remote_mounts, "temp_mount", lambda m: self.mount(m["id"]))
        monkeypatch.setattr(remote_mounts, "temp_unmount", lambda m: self.unmount(m["id"]))
        monkeypatch.setattr(remote_mounts, "is_mounted", lambda m: self.mounted)
        monkeypatch.setattr(remote_mounts, "_ssh_key_path", lambda u: "/k" if key else None)
        monkeypatch.setattr(task_runner, "do_rsync", self.rsync)
        self.rsync_fails = False

    def host_up(self, host, ports):
        if self.shut:
            return not self.goes_down
        return self.up or self.rounds >= self.ready_after and self.ready_after > 0

    def services_ready(self, host, ports):
        self.rounds += 1
        ok = self.rounds > self.ready_after and self.ready_after >= 0 and self.ready_after < 10**6
        if ok:
            self.up = True
        return ok

    def ssh_shutdown(self, host, user, port, key, command="systemctl poweroff"):
        self.commands.append(command)
        self.events.append(f"shutdown:{user}@{host}:{port}:{key}")
        self.shut = self.shutdown_ok
        return (True, "") if self.shutdown_ok else (False, "Permission denied")

    def mount(self, mount_id):
        self.events.append("mount")
        if self.mount_ok:
            self.mounted = True
            return {"success": True}
        return {"success": False, "error_code": "remote_mounts.mount_failed", "error_context": {"detail": "host is down"}}

    def unmount(self, mount_id):
        self.events.append("unmount")
        if self.unmount_ok:
            self.mounted = False
            return {"success": True}
        return {"success": False, "error_code": "remote_mounts.unmount_failed", "error_context": {"detail": "target is busy"}}

    def rsync(self, task, log, deadline):
        self.events.append("rsync")
        if self.rsync_fails:
            log.add("rsync exited with code 23")
            raise task_runner.StepFailed("rsync_failed")


def remote_task(env, **remote):
    state_store.save(remote_mounts.CONFIG_FILE, {"mounts": [REMOTE_MOUNT]})
    cfg = {"mount_id": "aabbccddeeff", "mac": "aa:bb:cc:dd:ee:ff", "boot_timeout": 120, "shutdown": True,
           "ssh_user": "root", "ssh_port": 22, "ssh_key_user": "nas-sync", **remote}
    return add({"name": "wake sync", "kind": "rsync", "source": str(env / "src"), "dest": "/mnt/nasty/d",
                "delete": False, "excludes": [], "remote": cfg})


def run_remote(task_id, clock=None):
    clock = clock or Clock()
    return task_runner.run_task(task_id, sleep=clock.sleep, clock=clock)


def test_full_cycle_wake_mount_sync_unmount_shutdown(env, monkeypatch):
    r = Remote(monkeypatch, up=False, ready_after=3)
    task_id = remote_task(env)
    assert run_remote(task_id) == 0
    assert r.events == ["wol:aa:bb:cc:dd:ee:ff", "mount", "rsync", "unmount", "shutdown:root@nasty:22:/k"]
    run = last_run(task_id)
    assert run["status"] == "ok" and "is off - sending Wake-on-LAN" in run["output"] and "nasty is down" in run["output"]


def test_shutdown_uses_the_configured_command(env, monkeypatch):
    r = Remote(monkeypatch, up=False, ready_after=1)
    task_id = remote_task(env, ssh_user="admin", shutdown_system="truenas_core", shutdown_command="shutdown -p now")
    assert run_remote(task_id) == 0
    assert r.commands == ["shutdown -p now"]


def test_a_server_that_was_already_on_is_left_on(env, monkeypatch):
    r = Remote(monkeypatch, up=True)
    task_id = remote_task(env)
    assert run_remote(task_id) == 0
    assert r.events == ["mount", "rsync", "unmount"]
    assert "already up - it will be left on" in last_run(task_id)["output"]


def test_a_disk_that_was_already_mounted_is_left_mounted(env, monkeypatch):
    r = Remote(monkeypatch, up=True)
    r.mounted = True
    assert run_remote(remote_task(env)) == 0
    assert r.events == ["rsync"]


def test_wake_timeout_fails_and_does_not_sync(env, monkeypatch):
    r = Remote(monkeypatch, up=False, ready_after=10**6)
    task_id = remote_task(env, boot_timeout=60)
    assert run_remote(task_id) == 1
    run = last_run(task_id)
    assert run["status"] == "failed" and run["reason"] == "wake_timeout" and "did not come up within 60 s" in run["output"]
    assert "rsync" not in r.events and "mount" not in r.events
    assert r.events.count("wol:aa:bb:cc:dd:ee:ff") >= 2  # the packet is repeated while waiting


def test_mount_failure(env, monkeypatch):
    r = Remote(monkeypatch, up=True, mount_ok=False)
    task_id = remote_task(env)
    assert run_remote(task_id) == 1
    assert last_run(task_id)["reason"] == "mount_failed" and "rsync" not in r.events


def test_failed_sync_still_shuts_down_what_it_woke(env, monkeypatch):
    r = Remote(monkeypatch, up=False, ready_after=1)
    r.rsync_fails = True
    task_id = remote_task(env)
    assert run_remote(task_id) == 1
    assert last_run(task_id)["reason"] == "rsync_failed"
    assert r.events[-2:] == ["unmount", "shutdown:root@nasty:22:/k"]


def test_failed_sync_leaves_an_already_running_server_alone(env, monkeypatch):
    r = Remote(monkeypatch, up=True)
    r.rsync_fails = True
    run_remote(remote_task(env))
    assert not any(e.startswith("shutdown") for e in r.events)


def test_busy_unmount_blocks_the_shutdown_and_fails_the_run(env, monkeypatch):
    r = Remote(monkeypatch, up=False, ready_after=1, unmount_ok=False)
    task_id = remote_task(env)
    assert run_remote(task_id) == 1
    run = last_run(task_id)
    assert run["reason"] == "unmount_failed" and "target is busy" in run["output"]
    assert not any(e.startswith("shutdown") for e in r.events)


def test_shutdown_command_failure_is_an_error(env, monkeypatch):
    Remote(monkeypatch, up=False, ready_after=1, shutdown_ok=False)
    task_id = remote_task(env)
    assert run_remote(task_id) == 1
    run = last_run(task_id)
    assert run["reason"] == "shutdown_failed" and "Permission denied" in run["output"]


def test_a_server_that_does_not_go_down_is_an_error(env, monkeypatch):
    Remote(monkeypatch, up=False, ready_after=1, goes_down=False)
    task_id = remote_task(env)
    assert run_remote(task_id) == 1
    assert last_run(task_id)["reason"] == "shutdown_failed" and "still answers" in last_run(task_id)["output"]


def test_missing_ssh_key_means_no_shutdown_and_an_error(env, monkeypatch):
    r = Remote(monkeypatch, up=False, ready_after=1, key=False)
    task_id = remote_task(env)
    assert run_remote(task_id) == 1
    assert last_run(task_id)["reason"] == "shutdown_failed" and "has no SSH key" in last_run(task_id)["output"]
    assert not any(e.startswith("shutdown") for e in r.events)


def test_shutdown_switched_off_leaves_the_server_on(env, monkeypatch):
    r = Remote(monkeypatch, up=False, ready_after=1)
    task_id = remote_task(env, shutdown=False)
    assert run_remote(task_id) == 0
    assert not any(e.startswith("shutdown") for e in r.events) and "stays on" in last_run(task_id)["output"]


def test_stopping_the_service_still_cleans_up(env, monkeypatch):
    r = Remote(monkeypatch, up=False, ready_after=1)
    monkeypatch.setattr(task_runner, "do_rsync", lambda *a: (_ for _ in ()).throw(task_runner.Aborted()))
    task_id = remote_task(env)
    assert run_remote(task_id) == 1
    run = last_run(task_id)
    assert run["reason"] == "aborted" and r.events[-2:] == ["unmount", "shutdown:root@nasty:22:/k"]


def test_the_remote_disk_was_deleted_meanwhile(env, monkeypatch):
    Remote(monkeypatch, up=True)
    task_id = remote_task(env)
    state_store.save(remote_mounts.CONFIG_FILE, {"mounts": []})
    assert run_remote(task_id) == 1
    assert last_run(task_id)["reason"] == "mount_missing"


# --------------------------------------------------------------------------
# system tasks
# --------------------------------------------------------------------------


def test_system_scrub(env, monkeypatch):
    calls = []
    from nas_monitor import health_schedule
    monkeypatch.setattr(health_schedule, "scrub_control", lambda name, action: calls.append((name, action)) or {"success": True})
    task_id = add({"name": "s", "kind": "system", "action": "scrub", "array": "md0"})
    assert task_runner.run_task(task_id) == 0 and calls == [("md0", "start")]
    monkeypatch.setattr(health_schedule, "scrub_control", lambda n, a: {"success": False, "error_code": "health.scrub_unsupported", "error_context": {}})
    assert task_runner.run_task(task_id) == 1 and last_run(task_id)["reason"] == "scrub_failed"


def test_system_smart_test(env, monkeypatch):
    seen = []
    monkeypatch.setattr(task_runner.system_tools, "find_binary", lambda n: f"/usr/sbin/{n}")
    monkeypatch.setattr(task_runner.system_tools, "run", lambda cmd, **k: seen.append(cmd) or (0, "Test has begun", ""))
    task_id = add({"name": "s", "kind": "system", "action": "smart_test", "device": "sda", "test": "long"})
    assert task_runner.run_task(task_id) == 0
    assert seen == [["/usr/sbin/smartctl", "-t", "long", "/dev/sda"]]


def test_reboot_records_success_before_it_happens(env, monkeypatch):
    order = []
    real_append = task_runner._append_run
    monkeypatch.setattr(task_runner, "_append_run", lambda tid, rec: (order.append(("record", rec["status"])), real_append(tid, rec))[1])
    monkeypatch.setattr(task_runner.system_tools, "run", lambda cmd, **k: order.append(("run", cmd)) or (0, "", ""))
    task_id = add({"name": "r", "kind": "system", "action": "reboot"})
    assert task_runner.run_task(task_id) == 0
    assert order.index(("record", "ok")) < order.index(("run", ["systemctl", "reboot"]))
    assert [r["status"] for r in scheduler.load_runs(task_id)] == ["ok"]


def test_a_failed_reboot_replaces_the_optimistic_record(env, monkeypatch):
    monkeypatch.setattr(task_runner.system_tools, "run", lambda cmd, **k: (1, "", "Access denied"))
    task_id = add({"name": "r", "kind": "system", "action": "reboot"})
    assert task_runner.run_task(task_id) == 1
    runs = scheduler.load_runs(task_id)
    assert [r["status"] for r in runs] == ["failed"] and runs[0]["reason"] == "reboot_failed"


# --------------------------------------------------------------------------
# remote_power building blocks
# --------------------------------------------------------------------------


@pytest.mark.parametrize("mac,expected", [
    ("AA:BB:CC:DD:EE:FF", "aa:bb:cc:dd:ee:ff"), ("aa-bb-cc-dd-ee-ff", "aa:bb:cc:dd:ee:ff"), (" 01:02:03:04:05:06 ", "01:02:03:04:05:06"),
    ("aa:bb:cc:dd:ee", None), ("aa:bb:cc:dd:ee:ff:00", None), ("aabbccddeeff", None), ("aa:bb-cc:dd:ee:ff", None),
    ("gg:bb:cc:dd:ee:ff", None), ("", None), (None, None), (5, None),
])
def test_normalize_mac(mac, expected):
    assert remote_power.normalize_mac(mac) == expected


def test_magic_packet_layout():
    packet = remote_power.magic_packet("aa:bb:cc:dd:ee:ff")
    assert len(packet) == 102 and packet[:6] == b"\xff" * 6 and packet[6:] == bytes.fromhex("aabbccddeeff") * 16


class FakeSock:
    sent: list = []
    fail_for: set = set()

    def setsockopt(self, *a):
        pass

    def sendto(self, data, addr):
        if addr[0] in FakeSock.fail_for:
            raise OSError("Network is unreachable")
        FakeSock.sent.append((data, addr))

    def close(self):
        pass


def test_send_wol_goes_to_every_broadcast_address(monkeypatch):
    FakeSock.sent, FakeSock.fail_for = [], set()
    monkeypatch.setattr(remote_power, "_broadcast_addresses", lambda: ["255.255.255.255", "192.168.0.255", "10.0.0.255"])
    assert remote_power.send_wol("aa:bb:cc:dd:ee:ff", sock_factory=FakeSock) == 3
    assert [a for _, a in FakeSock.sent] == [("255.255.255.255", 9), ("192.168.0.255", 9), ("10.0.0.255", 9)]
    assert all(d == remote_power.magic_packet("aa:bb:cc:dd:ee:ff") for d, _ in FakeSock.sent)


def test_send_wol_survives_one_bad_route_but_not_all(monkeypatch):
    monkeypatch.setattr(remote_power, "_broadcast_addresses", lambda: ["255.255.255.255", "192.168.0.255"])
    FakeSock.sent, FakeSock.fail_for = [], {"255.255.255.255"}
    assert remote_power.send_wol("aa:bb:cc:dd:ee:ff", sock_factory=FakeSock) == 1
    FakeSock.fail_for = {"255.255.255.255", "192.168.0.255"}
    with pytest.raises(OSError):
        remote_power.send_wol("aa:bb:cc:dd:ee:ff", sock_factory=FakeSock)


def test_wait_for_polls_until_true_or_timeout():
    clock = Clock()
    n = {"c": 0}

    def check():
        n["c"] += 1
        return n["c"] >= 4
    assert remote_power.wait_for(check, 60, interval=5, sleep=clock.sleep, clock=clock) is True and clock.t == 15
    clock2, rounds = Clock(), []
    assert remote_power.wait_for(lambda: False, 20, interval=5, sleep=clock2.sleep, clock=clock2, each_round=lambda: rounds.append(1)) is False
    assert clock2.t == 20 and len(rounds) == 4


def test_host_up_and_services_ready(monkeypatch):
    monkeypatch.setattr(remote_power, "pings", lambda h: False)
    monkeypatch.setattr(remote_power, "tcp_open", lambda h, p, timeout=2.0: p == 445)
    assert remote_power.host_up("h", [22, 445]) is True and remote_power.host_up("h", [22]) is False
    assert remote_power.services_ready("h", [445]) is True
    assert remote_power.services_ready("h", [445, 22]) is False  # every port must answer
    assert remote_power.services_ready("h", []) is False
    monkeypatch.setattr(remote_power, "pings", lambda h: True)
    assert remote_power.host_up("h", []) is True


@pytest.mark.parametrize("user,expected", [("root", "systemctl poweroff"), ("backup", "sudo -n systemctl poweroff")])
def test_ssh_shutdown_command(monkeypatch, user, expected):
    seen = []
    monkeypatch.setattr(remote_power.system_tools, "find_binary", lambda n: "/usr/bin/ssh")
    monkeypatch.setattr(remote_power.system_tools, "run", lambda cmd, **k: seen.append(cmd) or (0, "", ""))
    assert remote_power.ssh_shutdown("nasty", user, 2222, "/k") == (True, "")
    cmd = seen[0]
    assert cmd[-1] == expected and cmd[-2] == f"{user}@nasty" and "-p" in cmd and "2222" in cmd and "BatchMode=yes" in cmd
    assert "StrictHostKeyChecking=no" not in " ".join(cmd)


@pytest.mark.parametrize("code,err,ok", [
    (0, "", True), (255, "Connection to nasty closed by remote host.", True), (255, "ssh: connect to host nasty port 22: No route to host", False),
    (1, "sudo: a password is required", False),
])
def test_ssh_shutdown_results(monkeypatch, code, err, ok):
    monkeypatch.setattr(remote_power.system_tools, "find_binary", lambda n: "/usr/bin/ssh")
    monkeypatch.setattr(remote_power.system_tools, "run", lambda cmd, **k: (code, "", err))
    assert remote_power.ssh_shutdown("h", "root", 22, "/k")[0] is ok


def test_a_one_off_task_switches_itself_off_after_its_run(env):
    import datetime
    t = datetime.datetime.now() - datetime.timedelta(minutes=2)
    task_id = add({"name": "once", "kind": "command", "command": "echo done",
                   "schedule": {"type": "once", "date": t.strftime("%Y-%m-%d"), "hour": t.hour, "minute": t.minute}})
    assert task_runner.run_task(task_id) == 0
    assert scheduler.get_task(task_id)["enabled"] is False and last_run(task_id)["status"] == "ok"


def test_a_one_off_task_run_early_by_hand_stays_armed(env):
    import datetime
    t = datetime.datetime.now() + datetime.timedelta(days=2)
    task_id = add({"name": "once", "kind": "command", "command": "true",
                   "schedule": {"type": "once", "date": t.strftime("%Y-%m-%d"), "hour": t.hour, "minute": t.minute}})
    task_runner.run_task(task_id)
    assert scheduler.get_task(task_id)["enabled"] is True


# --------------------------------------------------------------------------
# a remote location mounted only for the run
# --------------------------------------------------------------------------

ENDPOINT_CFG = {"side": "source", "mac": "aa:bb:cc:dd:ee:ff", "boot_timeout": 120, "shutdown": True, "ssh_user": "root", "ssh_port": 22,
                "ssh_key_user": "nas-sync",
                "endpoint": {"protocol": "smb", "host": "storage1", "remote_path": "backup", "smb_user": "jan", "smb_domain": "", "smb_version": "auto"}}


def endpoint_task(env, **over):
    remote = {**ENDPOINT_CFG, **over.pop("remote", {})}
    return add({"name": "ep", "kind": "rsync", "source": "/dane", "dest": str(env / "dst"), "delete": False, "excludes": [],
                "remote": remote, **over})


def test_endpoint_full_cycle_uses_the_temporary_mount_point(env, monkeypatch):
    r = Remote(monkeypatch, up=False, ready_after=2)
    monkeypatch.setattr(remote_mounts, "RUN_MOUNT_DIR", str(env / "run"))
    seen = {}
    monkeypatch.setattr(task_runner, "do_rsync", lambda task, log, deadline: seen.update(task) or r.events.append("rsync"))
    task_id = endpoint_task(env)
    assert run_remote(task_id) == 0
    assert r.events == ["wol:aa:bb:cc:dd:ee:ff", "mount", "rsync", "unmount", "shutdown:root@storage1:22:/k"]
    assert seen["source"] == f"{env}/run/task-{task_id}/dane" and seen["dest"] == str(env / "dst") and seen["_dest_protocol"] is None


def test_endpoint_on_the_destination_side_and_smb_flags(env, monkeypatch):
    calls = fake_rsync_binary(env, monkeypatch)
    monkeypatch.setattr(remote_mounts, "RUN_MOUNT_DIR", str(env / "run"))
    real_do_rsync = task_runner.do_rsync
    Remote(monkeypatch, up=True)
    monkeypatch.setattr(task_runner, "do_rsync", real_do_rsync)
    task_id = add({"name": "ep2", "kind": "rsync", "source": str(env / "src"), "dest": "/kopie", "delete": False, "excludes": [],
                   "remote": {**ENDPOINT_CFG, "side": "dest", "shutdown": False}})
    monkeypatch.setattr(remote_mounts, "temp_mount", lambda m: (os.makedirs(m["mountpoint"] + "/kopie", exist_ok=True), {"success": True})[1])
    # the real rsync runner compares against time.monotonic(): use the real clock here, only sleeping is faked
    code = task_runner.run_task(task_id, sleep=lambda seconds: None)
    assert code == 0, last_run(task_id)
    args = calls.read_text()
    assert "--no-perms" in args and f"-- {env}/src/ {env}/run/task-{task_id}/kopie/" in args


def test_endpoint_without_a_mac_needs_the_server_to_be_up(env, monkeypatch):
    r = Remote(monkeypatch, up=False, ready_after=1)
    monkeypatch.setattr(remote_mounts, "RUN_MOUNT_DIR", str(env / "run"))
    task_id = endpoint_task(env, remote={"mac": "", "shutdown": False})
    assert run_remote(task_id) == 1
    run = last_run(task_id)
    assert run["reason"] == "host_down" and "start it by hand" in run["output"] and r.events == []
    r2 = Remote(monkeypatch, up=True)
    assert run_remote(task_id) == 0 and r2.events == ["mount", "rsync", "unmount"]


def test_endpoint_mount_failure(env, monkeypatch):
    r = Remote(monkeypatch, up=True, mount_ok=False)
    monkeypatch.setattr(remote_mounts, "RUN_MOUNT_DIR", str(env / "run"))
    task_id = endpoint_task(env)
    assert run_remote(task_id) == 1 and last_run(task_id)["reason"] == "mount_failed" and "rsync" not in r.events


# --------------------------------------------------------------------------
# live view
# --------------------------------------------------------------------------


def test_a_run_writes_a_live_file_that_keeps_the_whole_output(env):
    task_id = add({"name": "c", "kind": "command", "command": "echo one; echo two"})
    task_runner.run_task(task_id)
    text = open(scheduler.live_path(task_id)).read()
    assert "task started" in text and "one\ntwo" in text and "command exited" not in text
    assert stat.S_IMODE(os.stat(scheduler.live_path(task_id)).st_mode) == 0o600


def test_a_new_run_starts_a_fresh_live_file(env):
    task_id = add({"name": "c", "kind": "command", "command": "echo run-$RANDOM"})
    task_runner.run_task(task_id)
    first = open(scheduler.live_path(task_id)).read()
    task_runner.run_task(task_id)
    second = open(scheduler.live_path(task_id)).read()
    assert second.count("task started") == 1 and first != second


def test_a_skipped_start_does_not_wipe_the_running_tasks_live_file(env):
    task_id = add({"name": "c", "kind": "command", "command": "true"})
    open(scheduler.live_path(task_id), "w").write("output of the run that is going\n")
    fd = os.open(os.path.join(str(env), f"nas-monitor-task-{task_id}.lock"), os.O_RDWR | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        task_runner.run_task(task_id)
    finally:
        os.close(fd)
    assert open(scheduler.live_path(task_id)).read() == "output of the run that is going\n"


def test_rsync_progress_goes_to_the_live_file_only_and_is_throttled(env, monkeypatch):
    log = task_runner.Log()
    log.open_live(str(env / "live.log"))
    clock = {"t": 100.0}
    monkeypatch.setattr(task_runner.time, "monotonic", lambda: clock["t"])
    log.raw("sending incremental file list")
    for i in range(5):
        log.raw(f"    {i}.00M  {i}%   10.00MB/s    0:00:0{i} (xfr#1, to-chk=9/10)")
        clock["t"] += 0.5
    clock["t"] += 5
    log.raw("  500.00M  50%   10.00MB/s    0:00:50 (xfr#2, to-chk=5/10)")
    live = open(env / "live.log").read().splitlines()
    assert live[0].endswith("sending incremental file list")
    assert sum("MB/s" in line for line in live) == 3     # 0s, 2.5s and 7.5s marks: at most one per interval
    assert list(log.lines) == ["sending incremental file list"]          # the history never gets progress lines


def test_live_file_is_trimmed_when_it_gets_too_big(env, monkeypatch):
    monkeypatch.setattr(task_runner, "LIVE_MAX_BYTES", 2000)
    monkeypatch.setattr(task_runner, "LIVE_KEEP_BYTES", 500)
    log = task_runner.Log()
    log.open_live(str(env / "live.log"))
    for i in range(200):
        log.raw(f"line number {i:04d} with some padding text")
    size = os.path.getsize(env / "live.log")
    text = open(env / "live.log").read()
    assert size <= 2000 + 100 and text.startswith("[...]") and "line number 0199" in text and "line number 0000" not in text


def test_rsync_command_asks_for_names_and_progress(env, monkeypatch):
    calls = fake_rsync_binary(env, monkeypatch)
    task_runner.run_task(rsync_task(env))
    assert "--info=name1,progress2" in calls.read_text()
    assert "--no-inc-recursive" in calls.read_text()
