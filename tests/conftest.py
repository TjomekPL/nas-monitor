"""Shared fixtures. Nothing in the suite may ever touch the real
/etc/mdadm/mdadm.conf, run update-initramfs, or write into the real
/etc/nas-monitor state directory (the app creates its session key there
on import), so all of those are redirected/stubbed for every test."""

import tempfile

import pytest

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
