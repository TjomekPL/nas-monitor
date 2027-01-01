from __future__ import annotations

import subprocess as _sp

_REAL_POPEN = _sp.Popen
from unittest.mock import MagicMock, patch

from nas_monitor import system_update


import pytest

_ORIGINAL_SPAWN = system_update._spawn


@pytest.fixture(autouse=True)
def _real_spawn(monkeypatch):
    """conftest stubs _spawn for the whole suite; these tests exercise the
    real one with subprocess.Popen mocked."""
    monkeypatch.setattr(system_update, "_spawn", _ORIGINAL_SPAWN)


def _find_binary_side_effect(name):
    return f"/usr/bin/{name}" if name in ("apt-get", "apt") else None


def _fake_run_factory(responses):
    """responses: dict mapping a substring of the joined command to a
    (code, stdout, stderr) tuple."""

    def _fake_run(cmd, timeout=8, **kwargs):
        joined = " ".join(cmd)
        for key, value in responses.items():
            if key in joined:
                return value
        return (1, "", f"unmocked command: {joined}")

    return _fake_run


def test_check_for_updates_apt_missing():
    with patch.object(system_update.system_tools, "find_binary", return_value=None):
        result = system_update.check_for_updates()
    assert result == {"available": False, "error_code": "system_update.apt_missing"}


def test_check_for_updates_refresh_failed():
    responses = {"update -qq": (1, "", "network unreachable")}
    with patch.object(system_update.system_tools, "find_binary", side_effect=_find_binary_side_effect), \
         patch.object(system_update.system_tools, "run", _fake_run_factory(responses)):
        result = system_update.check_for_updates()
    assert result["available"] is True
    assert result["error_code"] == "system_update.refresh_failed"


def test_check_for_updates_lists_upgradable_packages():
    apt_list_output = (
        "Listing...\n"
        "openssh-server/stable 1:9.2p1-2 amd64 [upgradable from: 1:9.2p1-1]\n"
        "curl/stable 7.88.1-10 amd64 [upgradable from: 7.88.1-9]\n"
    )
    responses = {
        "update -qq": (0, "", ""),
        "list --upgradable": (0, apt_list_output, ""),
    }
    with patch.object(system_update.system_tools, "find_binary", side_effect=_find_binary_side_effect), \
         patch.object(system_update.system_tools, "run", _fake_run_factory(responses)), \
         patch.object(system_update.os.path, "isfile", return_value=False):
        result = system_update.check_for_updates()
    assert result["available"] is True
    assert result["count"] == 2
    assert [p["name"] for p in result["packages"]] == ["openssh-server", "curl"]
    first = result["packages"][0]
    assert first["new_version"] == "1:9.2p1-2"
    assert first["old_version"] == "1:9.2p1-1"
    assert first["arch"] == "amd64"
    assert first["security"] is False
    assert result["update_available"] is True
    assert result["reboot_required"] is False


def test_check_for_updates_none_upgradable():
    responses = {
        "update -qq": (0, "", ""),
        "list --upgradable": (0, "Listing...\n", ""),
    }
    with patch.object(system_update.system_tools, "find_binary", side_effect=_find_binary_side_effect), \
         patch.object(system_update.system_tools, "run", _fake_run_factory(responses)), \
         patch.object(system_update.os.path, "isfile", return_value=False):
        result = system_update.check_for_updates()
    assert result["count"] == 0
    assert result["update_available"] is False


def test_check_for_updates_flags_reboot_required():
    responses = {
        "update -qq": (0, "", ""),
        "list --upgradable": (0, "Listing...\n", ""),
    }
    with patch.object(system_update.system_tools, "find_binary", side_effect=_find_binary_side_effect), \
         patch.object(system_update.system_tools, "run", _fake_run_factory(responses)), \
         patch.object(system_update.os.path, "isfile", return_value=True):
        result = system_update.check_for_updates()
    assert result["reboot_required"] is True


def test_check_for_updates_list_failed():
    responses = {
        "update -qq": (0, "", ""),
        "list --upgradable": (1, "", "dpkg error"),
    }
    with patch.object(system_update.system_tools, "find_binary", side_effect=_find_binary_side_effect), \
         patch.object(system_update.system_tools, "run", _fake_run_factory(responses)):
        result = system_update.check_for_updates()
    assert result["error_code"] == "system_update.list_failed"


def test_apply_updates_apt_missing():
    with patch.object(system_update.system_tools, "find_binary", return_value=None), \
         patch.object(system_update.subprocess, "Popen") as mock_popen:
        result = system_update.apply_updates()
    assert result == {"success": False, "error_code": "system_update.apt_missing"}
    mock_popen.assert_not_called()


def _popen_script(mock_popen):
    args, kwargs = mock_popen.call_args
    return args[0][-1], kwargs


def test_apply_updates_all_launches_detached_process(tmp_path):
    log = tmp_path / "su.log"
    with patch.object(system_update, "LOG_DIR", str(tmp_path)), patch.object(system_update, "LOG_PATH", str(log)), \
         patch.object(system_update.system_tools, "find_binary", side_effect=_find_binary_side_effect), \
         patch.object(system_update.subprocess, "Popen") as mock_popen:
        result = system_update.apply_updates()
    assert result == {"success": True}
    script, kwargs = _popen_script(mock_popen)
    assert "apt-get" in script
    assert " upgrade" in script and "--only-upgrade" not in script
    assert system_update.DONE_MARKER in script
    assert kwargs.get("start_new_session") is True
    assert log.exists()


def test_apply_updates_selected_installs_only_those(tmp_path):
    with patch.object(system_update, "LOG_DIR", str(tmp_path)), patch.object(system_update, "LOG_PATH", str(tmp_path / "su.log")), \
         patch.object(system_update.system_tools, "find_binary", side_effect=_find_binary_side_effect), \
         patch.object(system_update.subprocess, "Popen") as mock_popen:
        result = system_update.apply_updates(["curl", "libssl3:amd64", "curl"])
    assert result == {"success": True}
    script, _ = _popen_script(mock_popen)
    assert "install --only-upgrade curl libssl3:amd64" in script


def test_apply_updates_rejects_empty_selection():
    with patch.object(system_update.system_tools, "find_binary", side_effect=_find_binary_side_effect), \
         patch.object(system_update.subprocess, "Popen") as mock_popen:
        result = system_update.apply_updates([])
    assert result == {"success": False, "error_code": "system_update.no_packages"}
    mock_popen.assert_not_called()


def test_apply_updates_rejects_unsafe_package_names():
    for bad in ["curl; rm -rf /", "-o Foo=bar", "$(id)", "Curl", "a b", "../x"]:
        with patch.object(system_update.system_tools, "find_binary", side_effect=_find_binary_side_effect), \
             patch.object(system_update.subprocess, "Popen") as mock_popen:
            result = system_update.apply_updates(["curl", bad])
        assert result["error_code"] == "system_update.invalid_package", bad
        mock_popen.assert_not_called()


def test_apply_updates_refuses_while_running(tmp_path):
    log = tmp_path / "su.log"
    log.write_text("Reading package lists...\n")
    with patch.object(system_update, "LOG_PATH", str(log)), \
         patch.object(system_update.system_tools, "find_binary", side_effect=_find_binary_side_effect), \
         patch.object(system_update.subprocess, "Popen") as mock_popen:
        result = system_update.apply_updates()
    assert result["error_code"] == "system_update.already_running"
    mock_popen.assert_not_called()


def test_script_retries_without_sandbox_and_reports_exit_code(tmp_path):
    """Runs the generated script for real with a stub apt-get that fails
    the sandboxed update once - the retry must carry the sandbox override
    and the final marker must carry exit=0."""
    stub = tmp_path / "apt-get"
    stub.write_text(
        "#!/bin/sh\n"
        'echo "apt-get $*" >> "$LOGFILE_CALLS"\n'
        'case "$*" in *Sandbox*) exit 0;; *update*) echo "E: seteuid 42 failed" >&2; exit 100;; *) exit 0;; esac\n'
    )
    stub.chmod(0o755)
    calls = tmp_path / "calls"
    log = tmp_path / "su.log"
    captured = {}

    def fake_popen(argv, **kwargs):
        proc = _REAL_POPEN(argv, stdout=kwargs["stdout"], stderr=kwargs["stderr"], env={"LOGFILE_CALLS": str(calls), "PATH": "/usr/bin:/bin"})
        captured["rc"] = proc.wait()

    with patch.object(system_update, "LOG_DIR", str(tmp_path)), patch.object(system_update, "LOG_PATH", str(log)), \
         patch.object(system_update.system_tools, "find_binary", return_value=str(stub)), \
         patch.object(system_update.subprocess, "Popen", side_effect=fake_popen):
        assert system_update.apply_updates(["curl"]) == {"success": True}
    text = log.read_text()
    assert "retrying with APT::Sandbox::User=root" in text
    assert "(exit=0)" in text
    seen = calls.read_text()
    assert "Sandbox::User=root update" in seen
    assert "install --only-upgrade curl" in seen
    progress = None
    with patch.object(system_update, "LOG_PATH", str(log)):
        progress = system_update.get_progress(0)
    assert progress["done"] is True and progress["exit_code"] == 0


def test_check_retries_when_apt_cannot_drop_privileges():
    seen = []

    def fake_run(cmd, timeout=8, **kwargs):
        joined = " ".join(cmd)
        seen.append(joined)
        if "update -qq" in joined and "Sandbox" not in joined:
            return (100, "", "E: seteuid 42 failed - seteuid (1: Operation not permitted)")
        if "update -qq" in joined:
            return (0, "", "")
        return (0, "Listing...\n", "")

    with patch.object(system_update.system_tools, "find_binary", side_effect=_find_binary_side_effect), \
         patch.object(system_update.system_tools, "run", fake_run), \
         patch.object(system_update, "is_running", return_value=False), \
         patch.object(system_update.os.path, "isfile", return_value=False):
        result = system_update.check_for_updates()
    assert result["update_available"] is False
    assert any("APT::Sandbox::User=root" in c for c in seen)


def test_check_does_not_retry_unrelated_failures():
    responses = {"update -qq": (100, "", "network unreachable")}
    with patch.object(system_update.system_tools, "find_binary", side_effect=_find_binary_side_effect), \
         patch.object(system_update.system_tools, "run", _fake_run_factory(responses)), \
         patch.object(system_update, "is_running", return_value=False):
        result = system_update.check_for_updates()
    assert result["error_code"] == "system_update.refresh_failed"


def test_check_skips_refresh_while_installing():
    calls = []

    def fake_run(cmd, timeout=8, **kwargs):
        calls.append(" ".join(cmd))
        return (0, "Listing...\n", "")

    with patch.object(system_update.system_tools, "find_binary", side_effect=_find_binary_side_effect), \
         patch.object(system_update.system_tools, "run", fake_run), \
         patch.object(system_update, "is_running", return_value=True), \
         patch.object(system_update.os.path, "isfile", return_value=False):
        result = system_update.check_for_updates()
    assert result["running"] is True
    assert not any("update -qq" in c for c in calls)


def test_parse_flags_security_suite():
    out = "Listing...\nopenssl/stable-security 3.0.15 amd64 [upgradable from: 3.0.14]\n"
    pkgs = system_update._parse_upgradable(out)
    assert pkgs[0]["security"] is True
    assert pkgs[0]["suite"] == "stable-security"


def test_read_log_missing_file(tmp_path):
    r = system_update.read_log(str(tmp_path / "nope.log"), 0)
    assert r["exists"] is False and r["chunk"] == ""


def test_read_log_returns_only_new_bytes_and_resets_on_truncation(tmp_path):
    log = tmp_path / "x.log"
    log.write_text("line1\nline2\n")
    first = system_update.read_log(str(log), 0)
    assert first["chunk"] == "line1\nline2\n" and first["next_offset"] == 12
    log.write_text("line1\nline2\nline3\n")
    second = system_update.read_log(str(log), first["next_offset"])
    assert second["chunk"] == "line3\n" and second["reset"] is False
    log.write_text("new\n")  # a new run truncated the log
    third = system_update.read_log(str(log), second["next_offset"])
    assert third["reset"] is True and third["chunk"] == "new\n"


def test_read_log_handles_invalid_utf8(tmp_path):
    log = tmp_path / "x.log"
    log.write_bytes(b"ok \xff\xfe done\n")
    assert "done" in system_update.read_log(str(log), 0)["chunk"]


def test_get_progress_no_log_yet(tmp_path):
    with patch.object(system_update, "LOG_PATH", str(tmp_path / "none.log")):
        result = system_update.get_progress(0)
    assert result["done"] is False and result["chunk"] == "" and result["running"] is False


def test_get_progress_running_then_done(tmp_path):
    log = tmp_path / "su.log"
    log.write_text("Calculating upgrade...\n")
    with patch.object(system_update, "LOG_PATH", str(log)), patch.object(system_update.os.path, "isfile", return_value=False):
        r = system_update.get_progress(0)
        assert r["done"] is False and r["running"] is True and "Calculating" in r["chunk"]
        log.write_text(f"Setting up curl...\n{system_update.DONE_MARKER} (exit=100) ===\n")
        r = system_update.get_progress(0)
    assert r["done"] is True and r["exit_code"] == 100 and r["running"] is False


def test_get_progress_reports_reboot_required(tmp_path):
    log = tmp_path / "su.log"
    log.write_text(f"x\n{system_update.DONE_MARKER} (exit=0) ===\n")
    with patch.object(system_update, "LOG_PATH", str(log)), patch.object(system_update.os.path, "isfile", return_value=True):
        assert system_update.get_progress(0)["reboot_required"] is True


def test_stale_log_without_marker_is_not_running(tmp_path):
    import os, time
    log = tmp_path / "su.log"
    log.write_text("started...\n")
    old = time.time() - system_update.RUNNING_STALE_SECONDS - 10
    os.utime(log, (old, old))
    with patch.object(system_update, "LOG_PATH", str(log)):
        assert system_update.is_running() is False


def test_reboot_required_marker_file():
    with patch.object(system_update.os.path, "isfile", return_value=True):
        assert system_update.reboot_required() is True


def test_reboot_required_debian_newer_kernel_installed(tmp_path):
    link = tmp_path / "vmlinuz"
    link.symlink_to("boot/vmlinuz-6.12.123+deb13-amd64")
    with patch.object(system_update, "KERNEL_LINK", str(link)), \
         patch.object(system_update.os.path, "isfile", return_value=False), \
         patch.object(system_update.os, "uname", return_value=MagicMock(release="6.12.122+deb13-amd64")):
        assert system_update.reboot_required() is True


def test_reboot_not_required_when_running_newest_kernel(tmp_path):
    link = tmp_path / "vmlinuz"
    link.symlink_to("boot/vmlinuz-6.12.123+deb13-amd64")
    with patch.object(system_update, "KERNEL_LINK", str(link)), \
         patch.object(system_update.os.path, "isfile", return_value=False), \
         patch.object(system_update.os, "uname", return_value=MagicMock(release="6.12.123+deb13-amd64")):
        assert system_update.reboot_required() is False


def test_reboot_not_required_without_kernel_link(tmp_path):
    with patch.object(system_update, "KERNEL_LINK", str(tmp_path / "missing")), \
         patch.object(system_update.os.path, "isfile", return_value=False):
        assert system_update.reboot_required() is False


# ---------------------------------------------------------------- reboot button

def test_reboot_schedules_a_delayed_systemctl_reboot(monkeypatch):
    seen = []
    monkeypatch.setattr(system_update, "_schedule_reboot", lambda cmd: seen.append(cmd) or (0, "", ""))
    monkeypatch.setattr(system_update.system_tools, "find_binary", lambda n: f"/usr/bin/{n}")
    with patch.object(system_update, "is_running", return_value=False):
        assert system_update.reboot_now([])["success"]
    assert seen == [["/usr/bin/systemd-run", "--quiet", "--collect", "--unit=nas-monitor-reboot", "--on-active=3", "/usr/bin/systemctl", "reboot"]]


def test_reboot_is_refused_while_apt_works_and_warns_about_running_tasks(monkeypatch):
    seen = []
    monkeypatch.setattr(system_update, "_schedule_reboot", lambda cmd: seen.append(cmd) or (0, "", ""))
    monkeypatch.setattr(system_update.system_tools, "find_binary", lambda n: f"/usr/bin/{n}")
    with patch.object(system_update, "is_running", return_value=True):
        assert system_update.reboot_now([], force=True)["error_code"] == "system_update.already_running"
    with patch.object(system_update, "is_running", return_value=False):
        res = system_update.reboot_now(["Nightly copy"])
        assert res["error_code"] == "system_update.tasks_running" and res["error_context"]["tasks"] == "Nightly copy"
        assert not seen
        assert system_update.reboot_now(["Nightly copy"], force=True)["success"] and len(seen) == 1


def test_reboot_failures_are_reported(monkeypatch):
    monkeypatch.setattr(system_update.system_tools, "find_binary", lambda n: None)
    with patch.object(system_update, "is_running", return_value=False):
        assert not system_update.reboot_now([])["success"]
    monkeypatch.setattr(system_update.system_tools, "find_binary", lambda n: f"/usr/bin/{n}")
    monkeypatch.setattr(system_update, "_schedule_reboot", lambda cmd: (1, "", "Failed to start"))
    with patch.object(system_update, "is_running", return_value=False):
        res = system_update.reboot_now([])
    assert res["error_code"] == "system_update.reboot_failed" and "Failed" in res["error_context"]["detail"]


def test_reboot_route(monkeypatch):
    from nas_monitor import app as app_module, scheduler
    monkeypatch.setattr(system_update, "is_running", lambda: False)
    monkeypatch.setattr(system_update.system_tools, "find_binary", lambda n: f"/usr/bin/{n}")
    monkeypatch.setattr(scheduler, "list_tasks", lambda: {"success": True, "tasks": [{"name": "busy", "running": True}, {"name": "idle", "running": False}]})
    client = app_module.app.test_client()
    blocked = client.post("/api/system/reboot", json={})
    assert blocked.status_code >= 400 and blocked.get_json()["error_code"] == "system_update.tasks_running"
    assert blocked.get_json()["error_context"]["tasks"] == "busy"
    assert client.post("/api/system/reboot", json={"force": "yes"}).status_code >= 400   # only a real true forces
    assert client.post("/api/system/reboot", json={"force": True}).get_json() == {"success": True}
