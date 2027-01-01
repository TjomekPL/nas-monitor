from __future__ import annotations

from unittest.mock import patch

import pytest

from nas_monitor import app as app_module
from nas_monitor import quota, state_store


def _find(name):
    return f"/usr/sbin/{name}"


REPQUOTA = """*** Report for project quotas on device /dev/md0
Block grace time: 7days; Inode grace time: 7days
                        Block limits                File limits
Project         used    soft    hard  grace    used  soft  hard  grace
----------------------------------------------------------------------
#1000     --       0       0       0              0     0     0
#1001     --  524288 2097152 2097152             12     0     0
"""


class Fake:
    """Records calls and answers by command name."""

    def __init__(self, fstype="ext4", quotaon_out="project quota on /srv/md0 (/dev/md0) is on", pid=0, repquota=REPQUOTA, fail=()):
        self.calls = []
        self.fstype = fstype
        self.quotaon_out = quotaon_out
        self.pid = pid
        self.repquota = repquota
        self.fail = set(fail)

    def __call__(self, cmd, timeout=8, **kw):
        self.calls.append(cmd)
        name = cmd[0].rsplit("/", 1)[-1]
        if name in self.fail:
            return (1, "", f"{name} boom")
        if name == "findmnt":
            return (0, f"/srv/md0 {self.fstype} /dev/md0\n", "")
        if name == "quotaon":
            return (0, self.quotaon_out, "")
        if name == "lsattr":
            return (0, f"{self.pid:>8} --------------e------- {cmd[-1]}\n", "")
        if name == "repquota":
            return (0, self.repquota, "")
        return (0, "", "")

    def names(self):
        return [c[0].rsplit("/", 1)[-1] for c in self.calls]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, "STATE_DIR", str(tmp_path))
    d = tmp_path / "share"
    d.mkdir()
    return str(d)


def _patched(fake):
    return patch.multiple(quota.system_tools, find_binary=_find, run=fake)


def test_ext4_with_quotas_on_is_ready(env):
    with _patched(Fake()):
        s = quota.filesystem_state(env)
    assert s["state"] == "ready" and s["fstype"] == "ext4" and s["mount_point"] == "/srv/md0"


def test_ext4_without_quotas_needs_enable(env):
    with _patched(Fake(quotaon_out="project quota on /srv/md0 (/dev/md0) is off")):
        s = quota.filesystem_state(env)
    assert s["state"] == "needs_enable" and s["device"] == "/dev/md0"


@pytest.mark.parametrize("fs,reason", [("btrfs", "btrfs_subvolume"), ("exfat", "filesystem"), ("ntfs", "filesystem")])
def test_other_filesystems_unsupported_with_reason(env, fs, reason):
    fake = Fake(fstype=fs)
    with _patched(fake):
        s = quota.filesystem_state(env)
    assert s["state"] == "unsupported" and s["reason"] == reason
    assert "quotaon" not in fake.names()


def test_xfs_is_supported(env):
    with _patched(Fake(fstype="xfs")):
        assert quota.filesystem_state(env)["state"] == "ready"


def test_missing_quota_tools_reported(env):
    def find(name):
        return None if name == "quotaon" else f"/usr/bin/{name}"
    with patch.multiple(quota.system_tools, find_binary=find, run=Fake()):
        s = quota.filesystem_state(env)
    assert s["state"] == "unsupported" and s["reason"] == "tools_missing"


def test_state_is_cached_per_mount_point(env):
    fake = Fake()
    cache = {}
    with _patched(fake):
        quota.filesystem_state(env, cache)
        quota.filesystem_state(env, cache)
    assert fake.names().count("quotaon") == 1


def test_get_share_quota_reads_limit_and_usage(env):
    with _patched(Fake(pid=1001)):
        q = quota.get_share_quota(env)
    assert q["limit_bytes"] == 2097152 * 1024
    assert q["used_bytes"] == 524288 * 1024


def test_get_share_quota_without_project_has_no_limit(env):
    with _patched(Fake(pid=0)):
        q = quota.get_share_quota(env)
    assert q["state"] == "ready" and q["limit_bytes"] is None


def test_set_quota_assigns_new_project_and_sets_limit(env):
    fake = Fake(pid=0)
    with _patched(fake):
        r = quota.set_share_quota(env, 2 * 1024**4)
    assert r["success"] is True and r["project_id"] == 1002  # repquota already has 1000, 1001
    chattr = next(c for c in fake.calls if c[0].endswith("chattr"))
    assert chattr[1:5] == ["-R", "-p", "1002", "+P"] and chattr[-1] == env
    setq = next(c for c in fake.calls if c[0].endswith("setquota"))
    assert setq[1:] == ["-P", "1002", "0", str(2 * 1024**4 // 1024), "0", "0", "/srv/md0"]
    assert state_store.load(quota.STATE_FILE)["last_id"] == 1002


def test_set_quota_reuses_existing_project_id_without_rewalking_tree(env):
    fake = Fake(pid=1001)
    with _patched(fake):
        r = quota.set_share_quota(env, 5 * 1024**3)
    assert r["success"] is True and r["project_id"] == 1001
    assert "chattr" not in fake.names()


def test_project_ids_are_never_reused(env):
    with _patched(Fake(pid=0, repquota="")):
        a = quota.set_share_quota(env, 10**9)["project_id"]
        b = quota.set_share_quota(env, 10**9)["project_id"]
    assert b == a + 1


def test_set_quota_rounds_up_to_whole_kib(env):
    fake = Fake(pid=1001)
    with _patched(fake):
        r = quota.set_share_quota(env, 10**9 + 1)
    assert r["limit_bytes"] % 1024 == 0 and r["limit_bytes"] >= 10**9 + 1


@pytest.mark.parametrize("bad,code", [("2TB", "quota.invalid_limit"), (True, "quota.invalid_limit"), (1.5, "quota.invalid_limit"), (-5, "quota.limit_too_small"), (100, "quota.limit_too_small")])
def test_set_quota_rejects_bad_limits(env, bad, code):
    fake = Fake()
    with _patched(fake):
        r = quota.set_share_quota(env, bad)
    assert r["success"] is False and r["error_code"] == code
    assert "setquota" not in fake.names()


def test_set_quota_refused_when_not_enabled(env):
    fake = Fake(quotaon_out="is off")
    with _patched(fake):
        r = quota.set_share_quota(env, 10**9)
    assert r["error_code"] == "quota.not_enabled" and r["error_context"]["mount_point"] == "/srv/md0"
    assert "setquota" not in fake.names() and "chattr" not in fake.names()


def test_set_quota_refused_on_unsupported_fs(env):
    with _patched(Fake(fstype="btrfs")):
        r = quota.set_share_quota(env, 10**9)
    assert r["error_code"] == "quota.unsupported" and r["error_context"]["reason"] == "btrfs_subvolume"


def test_set_quota_missing_path(tmp_path):
    with _patched(Fake()):
        r = quota.set_share_quota(str(tmp_path / "nope"), 10**9)
    assert r["error_code"] == "quota.path_missing"


def test_set_quota_surfaces_command_failures(env):
    with _patched(Fake(pid=1001, fail={"setquota"})):
        r = quota.set_share_quota(env, 10**9)
    assert r["success"] is False and r["error_code"] == "system.command_failed"
    with _patched(Fake(pid=0, fail={"chattr"})):
        r = quota.set_share_quota(env, 10**9)
    assert r["error_code"] == "system.command_failed"


def test_clear_quota_zeroes_limit_but_keeps_project(env):
    fake = Fake(pid=1001)
    with _patched(fake):
        r = quota.set_share_quota(env, None)
    assert r == {"success": True, "limit_bytes": None}
    setq = next(c for c in fake.calls if c[0].endswith("setquota"))
    assert setq[1:] == ["-P", "1001", "0", "0", "0", "0", "/srv/md0"]
    assert "chattr" not in fake.names()


def test_clear_quota_is_a_noop_without_a_limit_or_support(env):
    fake = Fake(pid=0)
    with _patched(fake):
        assert quota.set_share_quota(env, 0)["success"] is True
    assert "setquota" not in fake.names()
    with _patched(Fake(fstype="exfat")):
        assert quota.set_share_quota(env, None)["success"] is True


# ---- API ------------------------------------------------------------------

@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


def _shares(path):
    return {"available": True, "shares": [{"name": "downloads", "path": path, "managed": True}]}


def test_api_shares_includes_quota_block(client, env):
    with patch.object(app_module.smb_shares, "list_shares", return_value=_shares(env)), _patched(Fake(pid=1001)):
        data = client.get("/api/shares").get_json()
    q = data["shares"][0]["quota"]
    assert q["state"] == "ready" and q["limit_bytes"] == 2097152 * 1024


def test_api_set_and_clear_quota(client, env):
    with patch.object(app_module.smb_shares, "list_shares", return_value=_shares(env)), _patched(Fake(pid=1001)):
        r = client.post("/api/shares/downloads/quota", json={"limit_bytes": 2 * 1024**4})
        assert r.status_code == 200 and r.get_json()["limit_bytes"] == 2 * 1024**4
        r = client.post("/api/shares/downloads/quota", json={"limit_bytes": None})
        assert r.status_code == 200 and r.get_json()["limit_bytes"] is None


def test_api_quota_unknown_share_is_404(client, env):
    with patch.object(app_module.smb_shares, "list_shares", return_value=_shares(env)):
        r = client.post("/api/shares/ghost/quota", json={"limit_bytes": 10**9})
    assert r.status_code == 404 and r.get_json()["error_code"] == "shares.not_found"


def test_api_quota_error_is_400_with_code(client, env):
    with patch.object(app_module.smb_shares, "list_shares", return_value=_shares(env)), _patched(Fake(quotaon_out="is off")):
        r = client.post("/api/shares/downloads/quota", json={"limit_bytes": 10**9})
    assert r.status_code == 400 and r.get_json()["error_code"] == "quota.not_enabled"
