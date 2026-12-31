from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from nas_monitor import app as app_module  # noqa: E402


class TestSharesBlockingUnmount(unittest.TestCase):
    def test_no_shares_at_all(self):
        with mock.patch.object(app_module.smb_shares, "list_shares", return_value={"available": True, "shares": []}):
            self.assertEqual(app_module._shares_blocking_unmount("/mnt/dane"), [])

    def test_share_exactly_at_the_mount_point(self):
        shares = {"available": True, "shares": [{"name": "cokolwiek", "path": "/mnt/dane"}]}
        with mock.patch.object(app_module.smb_shares, "list_shares", return_value=shares):
            self.assertEqual(app_module._shares_blocking_unmount("/mnt/dane"), ["cokolwiek"])

    def test_share_nested_under_the_mount_point(self):
        shares = {"available": True, "shares": [{"name": "test-2", "path": "/mnt/Test/test-2"}]}
        with mock.patch.object(app_module.smb_shares, "list_shares", return_value=shares):
            self.assertEqual(app_module._shares_blocking_unmount("/mnt/Test"), ["test-2"])

    def test_unrelated_share_is_not_blocking(self):
        shares = {"available": True, "shares": [{"name": "inny", "path": "/srv/inny"}]}
        with mock.patch.object(app_module.smb_shares, "list_shares", return_value=shares):
            self.assertEqual(app_module._shares_blocking_unmount("/mnt/dane"), [])

    def test_does_not_false_positive_on_a_similarly_prefixed_sibling_path(self):
        # /mnt/dane2 must not be treated as "under /mnt/dane" just
        # because the string starts the same way
        shares = {"available": True, "shares": [{"name": "sibling", "path": "/mnt/dane2/x"}]}
        with mock.patch.object(app_module.smb_shares, "list_shares", return_value=shares):
            self.assertEqual(app_module._shares_blocking_unmount("/mnt/dane"), [])

    def test_multiple_blocking_shares_all_listed(self):
        shares = {"available": True, "shares": [
            {"name": "test-1", "path": "/mnt/Test/test-1"},
            {"name": "test-2", "path": "/mnt/Test/test-2"},
            {"name": "inny", "path": "/srv/inny"},
        ]}
        with mock.patch.object(app_module.smb_shares, "list_shares", return_value=shares):
            self.assertEqual(app_module._shares_blocking_unmount("/mnt/Test"), ["test-1", "test-2"])


class TestApiDiskUnmount(unittest.TestCase):
    def setUp(self):
        app_module.app.config["TESTING"] = True
        self.client = app_module.app.test_client()

    def test_refuses_without_confirmation_when_shares_are_in_the_way(self):
        disks = [{"name": "sdb", "mount_point": "/srv/Test"}]
        shares = {"available": True, "shares": [{"name": "test-2", "path": "/srv/Test/test-2"}]}
        with mock.patch.object(app_module.disk_mutate, "list_manageable_disks", return_value=disks), \
             mock.patch.object(app_module.smb_shares, "list_shares", return_value=shares), \
             mock.patch.object(app_module.smb_shares, "delete_share") as mock_delete, \
             mock.patch.object(app_module.disk_mutate, "unmount_disk") as mock_unmount:
            res = self.client.post("/api/disks/sdb/unmount", json={})

        self.assertEqual(res.status_code, 400)
        data = res.get_json()
        self.assertEqual(data["error_code"], "disks.unmount_blocked_by_shares")
        self.assertEqual(data["error_context"]["shares"], "test-2")
        mock_delete.assert_not_called()
        mock_unmount.assert_not_called()

    def test_deletes_blocking_shares_then_unmounts_when_confirmed(self):
        # His explicit expectation: confirming should DELETE the
        # dependent share(s) (files preserved, same as any normal share
        # delete) and THEN unmount - not just fail a second time.
        disks = [{"name": "sdb", "mount_point": "/srv/Test"}]
        shares = {"available": True, "shares": [{"name": "test-2", "path": "/srv/Test/test-2"}]}
        with mock.patch.object(app_module.disk_mutate, "list_manageable_disks", return_value=disks), \
             mock.patch.object(app_module.smb_shares, "list_shares", return_value=shares), \
             mock.patch.object(app_module.smb_shares, "delete_share", return_value={"success": True}) as mock_delete, \
             mock.patch.object(app_module.disk_mutate, "unmount_disk", return_value={"success": True}) as mock_unmount:
            res = self.client.post("/api/disks/sdb/unmount", json={"delete_blocking_shares": True})

        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data["success"])
        self.assertEqual(data["deleted_shares"], ["test-2"])
        mock_delete.assert_called_once_with("test-2", delete_files=False)
        mock_unmount.assert_called_once()

    def test_unmounts_normally_when_no_shares_are_in_the_way(self):
        disks = [{"name": "sdb", "mount_point": "/srv/dane"}]
        shares = {"available": True, "shares": []}
        with mock.patch.object(app_module.disk_mutate, "list_manageable_disks", return_value=disks), \
             mock.patch.object(app_module.smb_shares, "list_shares", return_value=shares), \
             mock.patch.object(app_module.smb_shares, "delete_share") as mock_delete, \
             mock.patch.object(app_module.disk_mutate, "unmount_disk", return_value={"success": True}):
            res = self.client.post("/api/disks/sdb/unmount", json={})

        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["deleted_shares"], [])
        mock_delete.assert_not_called()


class TestApiNetworkSetHostname(unittest.TestCase):
    def setUp(self):
        app_module.app.config["TESTING"] = True
        self.client = app_module.app.test_client()

    def test_success(self):
        with mock.patch.object(app_module.network_mutate, "set_hostname", return_value={"success": True, "hostname": "nas1"}):
            res = self.client.post("/api/network/hostname", json={"hostname": "nas1"})
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data["success"])
        self.assertEqual(data["hostname"], "nas1")

    def test_failure(self):
        with mock.patch.object(app_module.network_mutate, "set_hostname", return_value={"success": False, "error_code": "network.invalid_hostname", "error_context": {}}):
            res = self.client.post("/api/network/hostname", json={"hostname": "!!!"})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.get_json()["error_code"], "network.invalid_hostname")


class TestApiRaidDelete(unittest.TestCase):
    def setUp(self):
        app_module.app.config["TESTING"] = True
        self.client = app_module.app.test_client()

    def test_cleans_up_a_blocking_share_even_when_the_array_is_already_unmounted(self):
        # Real report: a share survived indefinitely across repeated
        # delete-and-recreate cycles, still browsable afterward - the
        # cascade used to only look for blocking shares when the array
        # was mounted AT THE MOMENT of deletion. Unmount-then-delete (a
        # completely normal sequence) skipped share cleanup entirely,
        # even though the share still pointed at this array's
        # deterministic mount path and a later array reusing the same
        # name would mount right back on top of it.
        arrays = [{"name": "md0", "mount_point": None, "mounted": False}]
        shares = {"available": True, "shares": [{"name": "test", "path": "/srv/md0/test"}]}
        with mock.patch.object(app_module.disk_mutate, "list_manageable_raid_arrays", return_value=arrays), \
             mock.patch.object(app_module.smb_shares, "list_shares", return_value=shares), \
             mock.patch.object(app_module.smb_shares, "delete_share", return_value={"success": True}) as mock_delete, \
             mock.patch.object(app_module.disk_mutate, "unmount_disk") as mock_unmount, \
             mock.patch.object(app_module.raid_mutate, "delete_raid_array", return_value={"success": True, "members": []}):
            res = self.client.post("/api/raid/md0/delete", json={"delete_blocking_shares": True})
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data["deleted_shares"], ["test"])
        mock_delete.assert_called_once_with("test", delete_files=False)
        mock_unmount.assert_not_called()  # already unmounted - nothing to unmount

    def test_refuses_without_confirmation_when_a_blocking_share_exists_even_if_unmounted(self):
        arrays = [{"name": "md0", "mount_point": None, "mounted": False}]
        shares = {"available": True, "shares": [{"name": "test", "path": "/srv/md0/test"}]}
        with mock.patch.object(app_module.disk_mutate, "list_manageable_raid_arrays", return_value=arrays), \
             mock.patch.object(app_module.smb_shares, "list_shares", return_value=shares), \
             mock.patch.object(app_module.smb_shares, "delete_share") as mock_delete, \
             mock.patch.object(app_module.raid_mutate, "delete_raid_array") as mock_delete_array:
            res = self.client.post("/api/raid/md0/delete", json={})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.get_json()["error_code"], "disks.unmount_blocked_by_shares")
        mock_delete.assert_not_called()
        mock_delete_array.assert_not_called()

    def test_delete_success_no_shares_still_unmounts_a_mounted_array(self):
        arrays = [{"name": "md0", "mount_point": "/srv/md0", "mounted": True}]
        with mock.patch.object(app_module.disk_mutate, "list_manageable_raid_arrays", return_value=arrays), \
             mock.patch.object(app_module.smb_shares, "list_shares", return_value={"available": True, "shares": []}), \
             mock.patch.object(app_module.disk_mutate, "unmount_disk", return_value={"success": True}) as mock_unmount, \
             mock.patch.object(app_module.raid_mutate, "delete_raid_array", return_value={"success": True, "members": ["/dev/sdb"]}):
            res = self.client.post("/api/raid/md0/delete", json={})
        self.assertEqual(res.status_code, 200)
        mock_unmount.assert_called_once_with("/dev/md0")


class TestApiRaidSmart(unittest.TestCase):
    def setUp(self):
        app_module.app.config["TESTING"] = True
        self.client = app_module.app.test_client()

    def test_aggregates_smart_for_every_member_disk(self):
        # An array device itself has no S.M.A.R.T. data of its own -
        # smartctl only ever knows about physical disks - real report:
        # "Sprawdź stan" on an array used to just fail with a flat "no
        # SMART data for md0" instead of showing anything useful.
        arrays = [{"name": "md0", "devices": [{"device": "/dev/sdb"}, {"device": "/dev/sdc"}]}]
        smart_by_device = {
            "/dev/sdb": {"available": True, "temperature_c": 34, "passed": True, "power_on_hours": 8760, "attributes": {"reallocated_sectors": 0, "pending_sectors": 0}},
            "/dev/sdc": {"available": True, "temperature_c": 41, "passed": False, "power_on_hours": 12000, "attributes": {"reallocated_sectors": 3, "pending_sectors": 1}},
        }
        with mock.patch.object(app_module.monitor, "get_raid_arrays", return_value=arrays), \
             mock.patch.object(app_module.monitor, "get_smart_health", side_effect=lambda p: smart_by_device[p]):
            res = self.client.get("/api/raid/md0/smart")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data["available"])
        by_name = {m["name"]: m for m in data["members"]}
        self.assertEqual(by_name["sdb"]["temperature_c"], 34)
        self.assertEqual(by_name["sdb"]["health"], "ok")
        self.assertEqual(by_name["sdc"]["temperature_c"], 41)
        # Real ask: besides temperature, the pre-failure indicators
        # (reallocated/pending sectors etc.) already collected server-
        # side were never actually surfaced anywhere in the UI.
        self.assertTrue(by_name["sdb"]["passed"])
        self.assertEqual(by_name["sdb"]["power_on_hours"], 8760)
        self.assertFalse(by_name["sdc"]["passed"])
        self.assertEqual(by_name["sdc"]["attributes"]["reallocated_sectors"], 3)

    def test_unknown_array_returns_404(self):
        with mock.patch.object(app_module.monitor, "get_raid_arrays", return_value=[]):
            res = self.client.get("/api/raid/md9/smart")
        self.assertEqual(res.status_code, 404)
        self.assertFalse(res.get_json()["available"])


class TestApiRaidRoutes(unittest.TestCase):
    def setUp(self):
        app_module.app.config["TESTING"] = True
        self.client = app_module.app.test_client()

    def test_create_success(self):
        with mock.patch.object(app_module.raid_mutate, "create_raid_array",
                                return_value={"success": True, "name": "md0", "path": "/dev/md0"}) as mock_create:
            res = self.client.post("/api/raid/create", json={"devices": ["/dev/sdb", "/dev/sdc"], "level": "1"})
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual((body["name"], body["path"], body["warnings"]), ("md0", "/dev/md0", []))
        mock_create.assert_called_once_with(["/dev/sdb", "/dev/sdc"], "1", spares=[], bitmap=False)

    def test_create_passes_spares_bitmap_and_persists_config(self):
        persist = mock.Mock(return_value=[{"code": "raid.initramfs_failed", "context": {}}])
        with mock.patch.object(app_module.raid_mutate, "create_raid_array",
                                return_value={"success": True, "name": "md0", "path": "/dev/md0"}) as mock_create, \
             mock.patch.object(app_module, "_persist_raid_config", persist), \
             mock.patch.object(app_module.disk_labels, "set_label") as mock_label:
            res = self.client.post("/api/raid/create", json={
                "devices": ["/dev/sdb", "/dev/sdc", "/dev/sdd"], "spares": ["/dev/sde"], "level": "5",
                "bitmap": True, "label": "dane"})
        mock_create.assert_called_once_with(["/dev/sdb", "/dev/sdc", "/dev/sdd"], "5", spares=["/dev/sde"], bitmap=True)
        persist.assert_called_once()
        mock_label.assert_called_once_with("md0", "dane")
        self.assertEqual(res.get_json()["warnings"][0]["code"], "raid.initramfs_failed")

    def test_create_can_format_and_mount_the_new_array(self):
        with mock.patch.object(app_module.raid_mutate, "create_raid_array",
                                return_value={"success": True, "name": "md0", "path": "/dev/md0"}), \
             mock.patch.object(app_module.disk_mutate, "format_disk",
                                return_value={"success": True, "mount_point": "/srv/md0"}) as mock_fmt:
            res = self.client.post("/api/raid/create", json={"devices": ["/dev/sdb", "/dev/sdc"], "level": "1", "filesystem": "ext4"})
        mock_fmt.assert_called_once_with("/dev/md0", "ext4", label="", auto_mount=True)
        self.assertEqual(res.get_json()["mount_point"], "/srv/md0")

    def test_failed_format_after_create_is_only_a_warning(self):
        with mock.patch.object(app_module.raid_mutate, "create_raid_array",
                                return_value={"success": True, "name": "md0", "path": "/dev/md0"}), \
             mock.patch.object(app_module.disk_mutate, "format_disk",
                                return_value={"success": False, "error_code": "disks.format_failed", "error_context": {}}):
            res = self.client.post("/api/raid/create", json={"devices": ["/dev/sdb", "/dev/sdc"], "level": "1", "filesystem": "ext4"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["warnings"][0]["code"], "raid.format_after_create_failed")

    def test_create_failure_returns_400_with_error_code(self):
        with mock.patch.object(app_module.raid_mutate, "create_raid_array",
                                return_value={"success": False, "error_code": "raid.not_enough_devices", "error_context": {}}):
            res = self.client.post("/api/raid/create", json={"devices": ["/dev/sdb"], "level": "5"})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.get_json()["error_code"], "raid.not_enough_devices")

    def test_detach_success(self):
        with mock.patch.object(app_module.raid_mutate, "detach_member", return_value={"success": True}) as mock_detach:
            res = self.client.post("/api/raid/md0/detach", json={"device": "/dev/sdb"})
        self.assertEqual(res.status_code, 200)
        mock_detach.assert_called_once_with("md0", "/dev/sdb")

    def test_add_success(self):
        with mock.patch.object(app_module.raid_mutate, "add_member", return_value={"success": True}) as mock_add:
            res = self.client.post("/api/raid/md0/add", json={"device": "/dev/sdb"})
        self.assertEqual(res.status_code, 200)
        mock_add.assert_called_once_with("md0", "/dev/sdb")

    def test_add_failure_returns_400(self):
        with mock.patch.object(app_module.raid_mutate, "add_member",
                                return_value={"success": False, "error_code": "raid.device_not_free", "error_context": {"device": "/dev/sdb"}}):
            res = self.client.post("/api/raid/md0/add", json={"device": "/dev/sdb"})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.get_json()["error_code"], "raid.device_not_free")


if __name__ == "__main__":
    unittest.main()


from nas_monitor.app import _track_sync_completion as _real_track_sync_completion


class TestSyncCompletionTracking(unittest.TestCase):
    """The autouse conftest stub replaces app._track_sync_completion; this
    class uses the real function, imported above before any stubbing."""

    def _run(self, previous, raid):
        saved = {}
        with mock.patch.object(app_module.state_store, "load", return_value=previous), \
             mock.patch.object(app_module.state_store, "save", side_effect=lambda f, d: saved.update(d)) as mock_save, \
             mock.patch.object(app_module.oplog, "log_event") as mock_log:
            _real_track_sync_completion(raid)
        return mock_log, mock_save, saved

    def test_finished_sync_is_logged_once_and_state_cleared(self):
        mock_log, _, saved = self._run({"md0": "resync"}, [{"name": "md0", "progress_percent": None}])
        mock_log.assert_called_once_with("raid", "sync_finished", "success", params={"array": "md0", "action": "resync"})
        self.assertEqual(saved, {})

    def test_still_syncing_logs_nothing_and_updates_state(self):
        mock_log, _, saved = self._run({}, [{"name": "md0", "progress_percent": 5.0, "progress_action": "recovery"}])
        mock_log.assert_not_called()
        self.assertEqual(saved, {"md0": "recovery"})

    def test_delayed_sync_counts_as_syncing(self):
        mock_log, _, saved = self._run({}, [{"name": "md1", "progress_percent": None, "progress_waiting": True, "progress_action": "resync"}])
        mock_log.assert_not_called()
        self.assertEqual(saved, {"md1": "resync"})

    def test_array_that_vanished_is_not_reported_as_finished(self):
        mock_log, _, _ = self._run({"md0": "resync"}, [])
        mock_log.assert_not_called()

    def test_unchanged_state_is_not_rewritten(self):
        _, mock_save, _ = self._run({"md0": "resync"}, [{"name": "md0", "progress_percent": 50.0, "progress_action": "resync"}])
        mock_save.assert_not_called()

    def test_bookkeeping_failure_never_raises(self):
        with mock.patch.object(app_module.state_store, "load", side_effect=OSError("disk")):
            _real_track_sync_completion([{"name": "md0"}])


class TestCsrfOriginCheck(unittest.TestCase):
    def setUp(self):
        app_module.app.config["TESTING"] = True
        self.client = app_module.app.test_client()

    def _post(self, **headers):
        with mock.patch.object(app_module.raid_mutate, "detach_member", return_value={"success": True}):
            return self.client.post("/api/raid/md0/detach", json={"device": "/dev/sdb"}, base_url="https://nas.local", headers=headers)

    def test_same_origin_post_passes(self):
        self.assertEqual(self._post(Origin="https://nas.local").status_code, 200)

    def test_default_port_is_normalised(self):
        self.assertEqual(self._post(Origin="https://nas.local:443").status_code, 200)

    def test_foreign_origin_is_blocked(self):
        res = self._post(Origin="https://evil.example")
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.get_json()["error_code"], "auth.csrf_blocked")

    def test_other_port_on_same_host_is_blocked(self):
        self.assertEqual(self._post(Origin="https://nas.local:8443").status_code, 403)

    def test_cross_site_fetch_metadata_is_blocked(self):
        self.assertEqual(self._post(**{"Sec-Fetch-Site": "cross-site"}).status_code, 403)

    def test_foreign_referer_is_blocked_when_no_origin(self):
        self.assertEqual(self._post(Referer="https://evil.example/page").status_code, 403)

    def test_no_origin_at_all_passes_non_browser_clients(self):
        self.assertEqual(self._post().status_code, 200)

    def test_get_is_never_checked(self):
        res = self.client.get("/api/layout/summary", base_url="https://nas.local", headers={"Origin": "https://evil.example"})
        self.assertNotEqual(res.status_code, 403)


class TestApiUsersDeleteMissingAccount(unittest.TestCase):
    """Regression: a stale page deleting an account that's already gone
    used to crash with a 500 (KeyError from pwd.getpwnam in ssh_keys)."""

    def test_missing_user_is_a_clean_404_and_nothing_is_cleaned_up(self):
        from nas_monitor import app as app_module
        with mock.patch.object(app_module.users, "user_exists", return_value=False), \
             mock.patch.object(app_module.smb, "remove_user") as remove_smb, \
             mock.patch.object(app_module.smb_shares, "remove_user_from_all_shares") as strip_shares:
            res = app_module.app.test_client().post("/api/users/ghost/delete", json={})
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.get_json()["error_code"], "users.not_found")
        remove_smb.assert_not_called()
        strip_shares.assert_not_called()

    def test_get_deployments_survives_a_missing_account(self):
        from nas_monitor import ssh_keys
        self.assertEqual(ssh_keys.get_deployments("ghost-account-xyz"), [])
