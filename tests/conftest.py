"""Shared fixtures. Nothing in the suite may ever touch the real
/etc/mdadm/mdadm.conf or run update-initramfs, so the app-level seam
that does is stubbed for every test by default."""

import pytest


@pytest.fixture(autouse=True)
def _no_real_mdadm_persist(monkeypatch):
    from nas_monitor import app as app_module
    monkeypatch.setattr(app_module, "_persist_raid_config", lambda: [])


@pytest.fixture(autouse=True)
def _no_real_sync_tracking(monkeypatch):
    from nas_monitor import app as app_module
    monkeypatch.setattr(app_module, "_track_sync_completion", lambda raid: None)
