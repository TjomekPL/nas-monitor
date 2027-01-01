"""Shared fixtures. Nothing in the suite may ever touch the real
/etc/mdadm/mdadm.conf, run update-initramfs, or write into the real
/etc/nas-monitor state directory (the app creates its session key there
on import), so all of those are redirected/stubbed for every test."""

import os
import tempfile

import pytest

# The alert engine's tick thread must never run inside the test suite.
os.environ["NAS_MONITOR_NO_BACKGROUND"] = "1"

# Must happen before any test module imports nas_monitor.app (which reads
# or creates the secret key in STATE_DIR at import time).
from nas_monitor import state_store

state_store.STATE_DIR = tempfile.mkdtemp(prefix="nas-monitor-tests-")


@pytest.fixture(autouse=True)
def _no_real_mdadm_persist(monkeypatch):
    from nas_monitor import app as app_module
    monkeypatch.setattr(app_module, "_persist_raid_config", lambda: [])


@pytest.fixture(autouse=True)
def _no_real_sync_tracking(monkeypatch):
    from nas_monitor import app as app_module
    monkeypatch.setattr(app_module, "_track_sync_completion", lambda raid: None)


@pytest.fixture(autouse=True)
def _no_real_system_update(monkeypatch, tmp_path):
    """The suite POSTs to /api/system-update/apply (fuzzing) - that must
    never start a real `apt-get upgrade` or write the real log."""
    from nas_monitor import system_update
    monkeypatch.setattr(system_update, "LOG_DIR", str(tmp_path))
    monkeypatch.setattr(system_update, "LOG_PATH", str(tmp_path / "system-update.log"))
    monkeypatch.setattr(system_update, "_spawn", lambda script: None)


@pytest.fixture(autouse=True)
def _no_real_self_update_log(monkeypatch, tmp_path):
    from nas_monitor import update_manager
    monkeypatch.setattr(update_manager, "SELF_UPDATE_LOG", str(tmp_path / "self-update.log"))


@pytest.fixture(autouse=True)
def _no_real_reboot(monkeypatch):
    """The suite POSTs to /api/system/reboot: it must never schedule a real reboot."""
    from nas_monitor import system_update
    monkeypatch.setattr(system_update, "_schedule_reboot", lambda cmd: (0, "", ""))
