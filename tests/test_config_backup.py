import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from nas_monitor import config_backup  # noqa: E402


class BackupCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, "state")
        os.makedirs(self.state)
        self.write(os.path.join(self.state, "auth-credentials.json"), '{"hash":"x"}')
        self.write(os.path.join(self.state, "stale.tmp"), "junk")
        self.shares = os.path.join(self.tmp, "shares.conf")
        self.write(self.shares, "[docs]\n   path = /srv/a\n")
        self.fstab = os.path.join(self.tmp, "fstab")
        self.write(self.fstab, "UUID=root / ext4 defaults 0 1\nUUID=aaa /srv/disk1 ext4 defaults,nofail 0 2\n")
        patches = [
            mock.patch("nas_monitor.config_backup.state_store.STATE_DIR", self.state),
            mock.patch("nas_monitor.config_backup.smb_shares.MANAGED_CONF_PATH", self.shares),
            mock.patch("nas_monitor.config_backup.smb_shares.MAIN_SMB_CONF", os.path.join(self.tmp, "smb.conf")),
            mock.patch.object(config_backup, "FSTAB", self.fstab),
            mock.patch.object(config_backup, "MDADM_CONF", os.path.join(self.tmp, "none")),
            mock.patch.object(config_backup, "HOSTNAME_FILE", os.path.join(self.tmp, "none2")),
            mock.patch("nas_monitor.config_backup.network.get_hostname", return_value="nas1"),
            mock.patch("nas_monitor.config_backup.users.list_system_users", return_value=[
                {"username": "anna", "display_name": "Anna", "uid": 1001, "gid": 1001, "home": "/home/anna", "shell": "/usr/sbin/nologin", "can_login": False, "groups": ["media"]}]),
            mock.patch("nas_monitor.config_backup.users.list_system_groups", return_value=[
                {"name": "media", "gid": 2001, "members": ["anna"]}]),
            mock.patch("nas_monitor.config_backup.system_tools.find_binary", side_effect=lambda n: f"/usr/sbin/{n}"),
        ]
        for p in patches:
            p.start()
        self.patches = patches

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, path, text):
        with open(path, "w") as fh:
            fh.write(text)

    def archive_to_file(self, passdb="anna:1001:AAA:BBB:[U]:LCT-1:\n"):
        def run(cmd, *a, **kw):
            return (0, passdb, "") if cmd[-2:] == ["-L", "-w"] else (0, "", "")
        with mock.patch("nas_monitor.config_backup.system_tools.run", side_effect=run), \
             mock.patch("nas_monitor.config_backup.pwd.getpwnam", side_effect=KeyError):
            data = config_backup.create_archive()
        path = os.path.join(self.tmp, "b.tar.gz")
        with open(path, "wb") as fh:
            fh.write(data)
        return path, data


class TestCreate(BackupCase):
    def test_alert_settings_are_kept_but_runtime_state_and_locks_are_not(self):
        for name in ("alerts_config.json", "alerts_state.json", "alerts-state.lock", "alerts-leader.lock"):
            self.write(os.path.join(self.state, name), "{}")
        _path, data = self.archive_to_file()
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            names = set(tar.getnames())
        self.assertIn("state/alerts_config.json", names)
        self.assertNotIn("state/alerts_state.json", names)
        self.assertFalse([n for n in names if n.endswith(".lock")])

    def test_archive_contents(self):
        _path, data = self.archive_to_file()
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            names = set(tar.getnames())
            manifest = json.load(tar.extractfile("manifest.json"))
        self.assertIn("state/auth-credentials.json", names)
        self.assertNotIn("state/stale.tmp", names)
        self.assertIn("files/nas-monitor-shares.conf", names)
        self.assertIn("files/fstab", names)
        self.assertIn("samba/passdb.txt", names)
        self.assertEqual(manifest["format"], 1)
        self.assertEqual(manifest["hostname"], "nas1")
        self.assertEqual(manifest["users"][0]["username"], "anna")

    def test_filename_has_no_unsafe_characters(self):
        with mock.patch("nas_monitor.config_backup.network.get_hostname", return_value='na s/../"x'):
            name = config_backup.suggested_filename()
        self.assertRegex(name, r"^nas-monitor-backup-[A-Za-z0-9_-]+-\d{8}-\d{4}\.tar\.gz$")


class TestRestore(BackupCase):
    def test_plan_changes_nothing(self):
        path, _ = self.archive_to_file()
        shutil.rmtree(self.state)
        self.write(self.fstab, "UUID=root / ext4 defaults 0 1\n")
        lines = []
        with mock.patch("nas_monitor.config_backup.system_tools.run") as run, \
             mock.patch.object(config_backup, "_group_exists", return_value=False), \
             mock.patch.object(config_backup.users, "user_exists", return_value=False), \
             mock.patch.object(config_backup, "_gid_taken", return_value=False), \
             mock.patch.object(config_backup, "_uid_taken", return_value=False), \
             mock.patch("nas_monitor.config_backup.pwd.getpwnam", side_effect=KeyError):
            rc = config_backup.restore(path, apply=False, out=lines.append)
        self.assertEqual(rc, 0)
        run.assert_not_called()
        self.assertFalse(os.path.exists(self.state))
        self.assertNotIn("srv/disk1", open(self.fstab).read())
        text = "\n".join(lines)
        self.assertIn("groupadd -g 2001 media", text)
        self.assertIn("useradd", text)
        self.assertIn("-u 1001", text)
        self.assertIn("Nothing was changed", text)

    def test_apply_restores_files_and_fstab_and_runs_commands(self):
        path, _ = self.archive_to_file()
        shutil.rmtree(self.state)
        self.write(self.shares, "old")
        self.write(self.fstab, "UUID=root / ext4 defaults 0 1")
        mount_dir = os.path.join(self.tmp, "srv")
        calls = []
        # fstab line points at /srv/disk1: redirect mkdir into tmp
        real_makedirs = os.makedirs
        with mock.patch("nas_monitor.config_backup.system_tools.run", side_effect=lambda c, *a, **k: (calls.append(c) or (0, "", ""))), \
             mock.patch.object(config_backup, "_group_exists", return_value=False), \
             mock.patch.object(config_backup.users, "user_exists", side_effect=lambda u: any(os.path.basename(c[0]) == "useradd" for c in calls)), \
             mock.patch.object(config_backup, "_gid_taken", return_value=False), \
             mock.patch.object(config_backup, "_uid_taken", return_value=False), \
             mock.patch("nas_monitor.config_backup.pwd.getpwnam", side_effect=KeyError), \
             mock.patch("nas_monitor.config_backup.os.makedirs", side_effect=lambda p, *a, **k: real_makedirs(p.replace("/srv", mount_dir), *a, **k) if p.startswith("/srv") else real_makedirs(p, *a, **k)):
            rc = config_backup.restore(path, apply=True, out=lambda m: None)
        self.assertEqual(rc, 0)
        self.assertEqual(open(os.path.join(self.state, "auth-credentials.json")).read(), '{"hash":"x"}')
        self.assertEqual(oct(os.stat(os.path.join(self.state, "auth-credentials.json")).st_mode & 0o777), "0o600")
        self.assertIn("[docs]", open(self.shares).read())
        self.assertTrue(os.path.exists(self.shares + ".pre-restore"))
        self.assertIn("UUID=aaa /srv/disk1 ext4 defaults,nofail 0 2", open(self.fstab).read())
        names = [os.path.basename(c[0]) for c in calls]
        self.assertEqual(names[:2], ["groupadd", "useradd"])
        self.assertIn("gpasswd", names)
        self.assertIn("pdbedit", names)

    def test_scheduled_tasks_are_backed_up_without_history_and_timers_are_recreated(self):
        from nas_monitor import scheduler
        task = {"id": "0123456789ab", "name": "nightly", "kind": "command", "command": "true", "enabled": True,
                "schedule": {"type": "daily", "hour": 1, "minute": 0}, "timeout_minutes": 5, "created": "x"}
        self.write(os.path.join(self.state, scheduler.CONFIG_FILE), json.dumps({"tasks": [task]}))
        self.write(os.path.join(self.state, "task_run_0123456789ab.json"), '{"runs": [{"status": "ok"}]}')
        path, data = self.archive_to_file()
        with tarfile.open(path) as tar:
            names = tar.getnames()
        self.assertIn(f"state/{scheduler.CONFIG_FILE}", names)
        self.assertFalse([n for n in names if "task_run_" in n])
        shutil.rmtree(self.state)
        applied = []
        with mock.patch("nas_monitor.config_backup.system_tools.run", return_value=(0, "", "")), \
             mock.patch.object(config_backup, "_group_exists", return_value=True), \
             mock.patch.object(config_backup.users, "user_exists", return_value=True), \
             mock.patch("nas_monitor.config_backup.pwd.getpwnam", side_effect=KeyError), \
             mock.patch.object(scheduler, "apply_units", side_effect=lambda t: applied.append(t["id"]) or {"success": True}):
            rc = config_backup.restore(path, apply=True, out=lambda m: None)
        self.assertEqual(rc, 0)
        self.assertEqual(applied, ["0123456789ab"])

    def test_rejects_non_backup_and_path_traversal(self):
        bad = os.path.join(self.tmp, "bad.tar.gz")
        with tarfile.open(bad, "w:gz") as tar:
            info = tarfile.TarInfo("../evil")
            info.size = 1
            tar.addfile(info, io.BytesIO(b"x"))
        with self.assertRaises(ValueError):
            config_backup.restore(bad, out=lambda m: None)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "..", "evil")))


class TestApi(unittest.TestCase):
    def test_download_endpoint_returns_attachment(self):
        from nas_monitor import app as A
        with mock.patch.object(A.config_backup, "create_archive", return_value=b"\x1f\x8bdata"), \
             mock.patch.object(A.config_backup, "suggested_filename", return_value="b.tar.gz"), \
             mock.patch.object(A.oplog, "log_event") as log:
            client = A.app.test_client()
            res = client.get("/api/backup/download")
        self.assertEqual(res.status_code, 200)
        self.assertIn('attachment; filename="b.tar.gz"', res.headers["Content-Disposition"])
        self.assertEqual(res.headers["Cache-Control"], "no-store")
        log.assert_called_once()


if __name__ == "__main__":
    unittest.main()
