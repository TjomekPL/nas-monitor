from __future__ import annotations

from unittest.mock import MagicMock, patch

from nas_monitor import update_manager


def _fake_run_factory(responses):
    """responses: dict mapping a tuple of args (after -C APP_DIR) to a
    (code, stdout, stderr) tuple, matched by prefix."""

    def _fake_run(cmd, timeout=8, **kwargs):
        joined = " ".join(cmd)
        for key, value in responses.items():
            if key in joined:
                return value
        return (1, "", f"unmocked command: {joined}")

    return _fake_run


def test_check_for_update_not_git_managed():
    with patch.object(update_manager.system_tools, "find_binary", return_value="/usr/bin/git"), \
         patch.object(update_manager.system_tools, "run", _fake_run_factory({
             "rev-parse --is-inside-work-tree": (1, "", "not a git repo"),
         })):
        result = update_manager.check_for_update()

    assert result == {"git_managed": False, "current_version": None, "update_available": False}


def test_check_for_update_reports_available():
    responses = {
        "rev-parse --is-inside-work-tree": (0, "true", ""),
        "describe --tags --always --dirty": (0, "v0.3", ""),
        "fetch --tags --quiet origin main": (0, "", ""),
        "describe --tags --always origin/main": (0, "v0.4", ""),
        "rev-list --count HEAD..origin/main": (0, "3", ""),
    }
    with patch.object(update_manager.system_tools, "find_binary", return_value="/usr/bin/git"), \
         patch.object(update_manager.system_tools, "run", _fake_run_factory(responses)):
        result = update_manager.check_for_update()

    assert result["git_managed"] is True
    assert result["current_version"] == "v0.3"
    assert result["latest_version"] == "v0.4"
    assert result["update_available"] is True
    assert result["commits_behind"] == 3


def test_check_for_update_up_to_date():
    responses = {
        "rev-parse --is-inside-work-tree": (0, "true", ""),
        "describe --tags --always --dirty": (0, "v0.4", ""),
        "fetch --tags --quiet origin main": (0, "", ""),
        "describe --tags --always origin/main": (0, "v0.4", ""),
        "rev-list --count HEAD..origin/main": (0, "0", ""),
    }
    with patch.object(update_manager.system_tools, "find_binary", return_value="/usr/bin/git"), \
         patch.object(update_manager.system_tools, "run", _fake_run_factory(responses)):
        result = update_manager.check_for_update()

    assert result["update_available"] is False
    assert result["commits_behind"] == 0


def test_check_for_update_fetch_failed():
    responses = {
        "rev-parse --is-inside-work-tree": (0, "true", ""),
        "describe --tags --always --dirty": (0, "v0.3", ""),
        "fetch --tags --quiet origin main": (1, "", "network unreachable"),
    }
    with patch.object(update_manager.system_tools, "find_binary", return_value="/usr/bin/git"), \
         patch.object(update_manager.system_tools, "run", _fake_run_factory(responses)):
        result = update_manager.check_for_update()

    assert result["git_managed"] is True
    assert result["update_available"] is False
    assert result["error_code"] == "update.fetch_failed"


def _find(name):
    return f"/usr/bin/{name}"


def _apply_responses(extra=None):
    r = {
        "rev-parse --is-inside-work-tree": (0, "true", ""),
        "fetch --tags --quiet origin main": (0, "", ""),
        "reset --hard origin/main": (0, "", ""),
        "describe --tags --always --dirty": (0, "v0.5", ""),
    }
    r.update(extra or {})
    return r


def test_apply_update_runs_install_sh_as_transient_unit_outside_the_service():
    """install.sh restarts nas-monitor; as a plain child it was killed by that restart
    mid-output. It must run as its own systemd unit and write a verdict line."""
    calls = []
    base = _fake_run_factory(_apply_responses({"systemd-run": (0, "", "")}))

    def run(cmd, timeout=8, **kw):
        calls.append(cmd)
        return base(cmd, timeout=timeout, **kw)

    with patch.object(update_manager.system_tools, "find_binary", side_effect=_find), \
         patch.object(update_manager.system_tools, "run", run), \
         patch.object(update_manager, "_path_exists", return_value=True), \
         patch.object(update_manager.subprocess, "Popen") as mock_popen:
        result = update_manager.apply_update()

    assert result == {"success": True, "version": "v0.5"}
    mock_popen.assert_not_called()
    cmd = next(c for c in calls if c[0].endswith("systemd-run"))
    assert f"--unit={update_manager.SELF_UPDATE_UNIT}" in cmd
    assert any(a.startswith("--property=StandardOutput=append:") for a in cmd)
    script = cmd[-1]
    assert "install.sh" in script and update_manager.APP_DIR in script
    assert update_manager.DONE_MARKER in script and "exit=$rc" in script


def test_apply_update_falls_back_to_detached_popen_without_systemd_run():
    def find(name):
        return None if name == "systemd-run" else f"/usr/bin/{name}"

    with patch.object(update_manager.system_tools, "find_binary", side_effect=find), \
         patch.object(update_manager.system_tools, "run", MagicMock(side_effect=_fake_run_factory(_apply_responses()))), \
         patch.object(update_manager, "_path_exists", return_value=True), \
         patch.object(update_manager.subprocess, "Popen") as mock_popen:
        result = update_manager.apply_update()

    assert result == {"success": True, "version": "v0.5"}
    args, kwargs = mock_popen.call_args
    assert "install.sh" in args[0][-1] and update_manager.DONE_MARKER in args[0][-1]
    assert kwargs.get("start_new_session") is True


def test_apply_update_reports_systemd_run_failure():
    responses = _apply_responses({"systemd-run": (1, "", "Unit nas-monitor-selfupdate.service already exists")})
    with patch.object(update_manager.system_tools, "find_binary", side_effect=_find), \
         patch.object(update_manager.system_tools, "run", MagicMock(side_effect=_fake_run_factory(responses))), \
         patch.object(update_manager, "_path_exists", return_value=True):
        result = update_manager.apply_update()
    assert result["success"] is False and result["error_code"] == "update.start_failed"
    assert "already exists" in result["error_context"]["detail"]


def test_get_progress_reports_verdict_from_log(tmp_path):
    log = tmp_path / "self-update.log"
    log.write_text(f"==> Instalacja usługi systemd...\nGotowe\n{update_manager.DONE_MARKER} (exit=0) ===\n")
    with patch.object(update_manager, "SELF_UPDATE_LOG", str(log)):
        r = update_manager.get_progress(0)
        assert r["done"] is True and r["exit_code"] == 0 and "Gotowe" in r["chunk"]
        log.write_text("==> pip...\n")
        r = update_manager.get_progress(0)
    assert r["done"] is False and r["exit_code"] is None


def test_apply_update_incomplete_checkout_after_reset():
    responses = {
        "rev-parse --is-inside-work-tree": (0, "true", ""),
        "fetch --tags --quiet origin main": (0, "", ""),
        "reset --hard origin/main": (0, "", ""),
    }
    with patch.object(update_manager.system_tools, "find_binary", return_value="/usr/bin/git"), \
         patch.object(update_manager.system_tools, "run", MagicMock(side_effect=_fake_run_factory(responses))), \
         patch.object(update_manager, "_path_exists", return_value=False), \
         patch.object(update_manager.subprocess, "Popen") as mock_popen:
        result = update_manager.apply_update()

    assert result == {"success": False, "error_code": "update.incomplete_checkout"}
    mock_popen.assert_not_called()


def test_apply_update_not_git_managed():
    with patch.object(update_manager.system_tools, "find_binary", return_value="/usr/bin/git"), \
         patch.object(update_manager.system_tools, "run", _fake_run_factory({
             "rev-parse --is-inside-work-tree": (1, "", ""),
         })):
        result = update_manager.apply_update()

    assert result == {"success": False, "error_code": "update.not_git_managed"}


def test_apply_update_fetch_failure_does_not_launch_install(): 
    responses = {
        "rev-parse --is-inside-work-tree": (0, "true", ""),
        "fetch --tags --quiet origin main": (1, "", "network unreachable"),
    }
    with patch.object(update_manager.system_tools, "find_binary", return_value="/usr/bin/git"), \
         patch.object(update_manager.system_tools, "run", _fake_run_factory(responses)), \
         patch.object(update_manager.subprocess, "Popen") as mock_popen:
        result = update_manager.apply_update()

    assert result == {"success": False, "error_code": "update.fetch_failed"}
    mock_popen.assert_not_called()


def test_apply_update_reset_failure_does_not_launch_install():
    responses = {
        "rev-parse --is-inside-work-tree": (0, "true", ""),
        "fetch --tags --quiet origin main": (0, "", ""),
        "reset --hard origin/main": (1, "", "conflict"),
    }
    with patch.object(update_manager.system_tools, "find_binary", return_value="/usr/bin/git"), \
         patch.object(update_manager.system_tools, "run", _fake_run_factory(responses)), \
         patch.object(update_manager.subprocess, "Popen") as mock_popen:
        result = update_manager.apply_update()

    assert result == {"success": False, "error_code": "update.apply_failed"}
    mock_popen.assert_not_called()


def test_git_binary_missing():
    with patch.object(update_manager.system_tools, "find_binary", return_value=None):
        result = update_manager.check_for_update()
    assert result == {"git_managed": False, "current_version": None, "update_available": False}
