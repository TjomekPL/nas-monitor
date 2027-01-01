from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from nas_monitor import raid_mutate  # noqa: E402


FREE_DISKS = [
    {"name": "sdb", "path": "/dev/sdb", "fstype": None, "mounted": False, "is_raid_member": False},
    {"name": "sdc", "path": "/dev/sdc", "fstype": None, "mounted": False, "is_raid_member": False},
    {"name": "sdd", "path": "/dev/sdd", "fstype": None, "mounted": False, "is_raid_member": False},
    {"name": "sde", "path": "/dev/sde", "fstype": None, "mounted": False, "is_raid_member": False},
]


class TestMinDevicesForLevel(unittest.TestCase):
    def test_raid3_is_not_offered_at_all(self):
        # mdadm itself doesn't support RAID3 - confirmed via research
        # earlier in this project (see disk_mutate/monitor notes).
        self.assertNotIn("3", raid_mutate.MIN_DEVICES_FOR_LEVEL)


class TestCreateRaidArray(unittest.TestCase):
    def test_rejects_unsupported_level(self):
        result = raid_mutate.create_raid_array(["/dev/sdb", "/dev/sdc"], "3")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.unsupported_level")

    def test_rejects_too_few_devices_for_the_level(self):
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=FREE_DISKS):
            result = raid_mutate.create_raid_array(["/dev/sdb", "/dev/sdc"], "5")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.not_enough_devices")
        self.assertEqual(result["error_context"]["needed"], 3)
        self.assertEqual(result["error_context"]["given"], 2)

    def test_rejects_duplicate_device_in_the_list(self):
        result = raid_mutate.create_raid_array(["/dev/sdb", "/dev/sdb"], "1")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.duplicate_device")

    def test_rejects_a_device_this_tool_does_not_manage(self):
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=FREE_DISKS):
            result = raid_mutate.create_raid_array(["/dev/sdb", "/dev/sdzz"], "1")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.unknown_device")
        self.assertEqual(result["error_context"]["device"], "/dev/sdzz")

    def test_rejects_a_device_that_already_has_a_filesystem(self):
        disks = [dict(d) for d in FREE_DISKS]
        disks[0]["fstype"] = "ext4"
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=disks):
            result = raid_mutate.create_raid_array(["/dev/sdb", "/dev/sdc"], "1")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.device_not_free")
        self.assertEqual(result["error_context"]["device"], "/dev/sdb")

    def test_rejects_a_mounted_device(self):
        disks = [dict(d) for d in FREE_DISKS]
        disks[0]["mounted"] = True
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=disks):
            result = raid_mutate.create_raid_array(["/dev/sdb", "/dev/sdc"], "1")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.device_not_free")

    def test_rejects_a_device_already_in_another_array(self):
        disks = [dict(d) for d in FREE_DISKS]
        disks[0]["is_raid_member"] = True
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=disks):
            result = raid_mutate.create_raid_array(["/dev/sdb", "/dev/sdc"], "1")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.device_not_free")

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value=None)
    def test_reports_missing_mdadm_tool(self, mock_find):
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=FREE_DISKS):
            result = raid_mutate.create_raid_array(["/dev/sdb", "/dev/sdc"], "1")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "system.tool_missing")

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value="/sbin/mdadm")
    @mock.patch.object(raid_mutate.system_tools, "run")
    def test_picks_the_first_free_array_name(self, mock_run, mock_find):
        mock_run.return_value = (0, "", "")
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=FREE_DISKS), \
             mock.patch.object(raid_mutate.disk_mutate, "list_manageable_raid_arrays", return_value=[]), \
             mock.patch.object(raid_mutate.monitor, "get_raid_arrays", return_value=[{"name": "md0"}]):
            result = raid_mutate.create_raid_array(["/dev/sdb", "/dev/sdc"], "1")
        self.assertTrue(result["success"])
        self.assertEqual(result["name"], "md1")
        self.assertEqual(result["path"], "/dev/md1")

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value="/sbin/mdadm")
    @mock.patch.object(raid_mutate.system_tools, "run")
    def test_builds_the_expected_mdadm_command(self, mock_run, mock_find):
        mock_run.return_value = (0, "", "")
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=FREE_DISKS), \
             mock.patch.object(raid_mutate.monitor, "get_raid_arrays", return_value=[]):
            raid_mutate.create_raid_array(["/dev/sdb", "/dev/sdc", "/dev/sdd"], "5")
        mock_run.assert_called_once_with(
            ["/sbin/mdadm", "--create", "/dev/md0", "--level=5", "--raid-devices=3", "--metadata=1.2", "--run",
             "/dev/sdb", "/dev/sdc", "/dev/sdd"],
            timeout=60,
        )

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value="/sbin/mdadm")
    @mock.patch.object(raid_mutate.system_tools, "run")
    def test_surfaces_mdadm_failure(self, mock_run, mock_find):
        mock_run.return_value = (1, "", "mdadm: super1.x cannot open /dev/sdb: Device or resource busy")
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=FREE_DISKS), \
             mock.patch.object(raid_mutate.monitor, "get_raid_arrays", return_value=[]):
            result = raid_mutate.create_raid_array(["/dev/sdb", "/dev/sdc"], "1")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "system.command_failed")

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value="/sbin/mdadm")
    @mock.patch.object(raid_mutate.system_tools, "run")
    def test_accepts_existing_free_arrays_as_devices_for_nested_raid(self, mock_run, mock_find):
        # His real scenario: two existing, unmounted RAID0 arrays
        # mirrored into a RAID1 on top - mdadm doesn't care whether a
        # --create argument is a physical disk or another /dev/mdN, and
        # neither does this check now that it also consults
        # list_manageable_raid_arrays().
        mock_run.return_value = (0, "", "")
        free_arrays = [
            {"path": "/dev/md0", "fstype": None, "mounted": False, "is_raid_member": False},
            {"path": "/dev/md1", "fstype": None, "mounted": False, "is_raid_member": False},
        ]
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=[]), \
             mock.patch.object(raid_mutate.disk_mutate, "list_manageable_raid_arrays", return_value=free_arrays), \
             mock.patch.object(raid_mutate.monitor, "get_raid_arrays", return_value=[{"name": "md0"}, {"name": "md1"}]):
            result = raid_mutate.create_raid_array(["/dev/md0", "/dev/md1"], "1")
        self.assertTrue(result["success"])
        mock_run.assert_called_once_with(
            ["/sbin/mdadm", "--create", "/dev/md2", "--level=1", "--raid-devices=2", "--metadata=1.2", "--run",
             "/dev/md0", "/dev/md1"],
            timeout=60,
        )

    def test_rejects_an_array_that_is_already_mounted_as_a_nested_device(self):
        mounted_array = [{"path": "/dev/md0", "fstype": "ext4", "mounted": True, "is_raid_member": False}]
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=[]), \
             mock.patch.object(raid_mutate.disk_mutate, "list_manageable_raid_arrays", return_value=mounted_array):
            result = raid_mutate.create_raid_array(["/dev/md0", "/dev/md1"], "1")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.device_not_free")

    def test_rejects_raid0_striped_over_raid0_arrays(self):
        # His real reaction on noticing the picker allowed this: two
        # RAID0 arrays striped into a THIRD RAID0 is mathematically
        # identical to one flat RAID0 across the same four disks
        # directly, with zero benefit and one more layer to manage.
        free_arrays = [
            {"path": "/dev/md0", "level": "raid0", "transport": "raid", "fstype": None, "mounted": False, "is_raid_member": False},
            {"path": "/dev/md1", "level": "raid0", "transport": "raid", "fstype": None, "mounted": False, "is_raid_member": False},
        ]
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=[]), \
             mock.patch.object(raid_mutate.disk_mutate, "list_manageable_raid_arrays", return_value=free_arrays):
            result = raid_mutate.create_raid_array(["/dev/md0", "/dev/md1"], "0")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.pointless_stripe_of_stripe")

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value="/sbin/mdadm")
    @mock.patch.object(raid_mutate.system_tools, "run")
    def test_still_allows_raid0_striped_over_redundant_arrays(self, mock_run, mock_find):
        # RAID0 over two RAID1 mirrors (real "1+0"-style topology) is a
        # completely different, genuinely useful case and must stay
        # allowed - only stripe-over-stripe is rejected.
        mock_run.return_value = (0, "", "")
        free_arrays = [
            {"path": "/dev/md0", "level": "raid1", "transport": "raid", "fstype": None, "mounted": False, "is_raid_member": False},
            {"path": "/dev/md1", "level": "raid1", "transport": "raid", "fstype": None, "mounted": False, "is_raid_member": False},
        ]
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=[]), \
             mock.patch.object(raid_mutate.disk_mutate, "list_manageable_raid_arrays", return_value=free_arrays):
            result = raid_mutate.create_raid_array(["/dev/md0", "/dev/md1"], "0")
        self.assertTrue(result["success"])

    def test_rejects_a_source_array_still_syncing(self):
        # Real report: a RAID6 still mid-initial-build (not degraded,
        # just not finished settling yet) showed up as pickable for
        # nesting into a brand new array on top of it.
        arrays = [
            {"path": "/dev/md0", "level": "raid6", "transport": "raid", "fstype": None, "mounted": False, "is_raid_member": False, "is_syncing": True, "is_degraded": False},
            {"path": "/dev/sdb", "level": None, "transport": "raid", "fstype": None, "mounted": False, "is_raid_member": False, "is_syncing": False, "is_degraded": False},
        ]
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=[]), \
             mock.patch.object(raid_mutate.disk_mutate, "list_manageable_raid_arrays", return_value=arrays):
            result = raid_mutate.create_raid_array(["/dev/md0", "/dev/sdb"], "1")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.source_array_not_stable")

    def test_rejects_a_source_array_that_is_degraded(self):
        arrays = [
            {"path": "/dev/md0", "level": "raid5", "transport": "raid", "fstype": None, "mounted": False, "is_raid_member": False, "is_syncing": False, "is_degraded": True},
            {"path": "/dev/md1", "level": "raid5", "transport": "raid", "fstype": None, "mounted": False, "is_raid_member": False, "is_syncing": False, "is_degraded": False},
        ]
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=[]), \
             mock.patch.object(raid_mutate.disk_mutate, "list_manageable_raid_arrays", return_value=arrays):
            result = raid_mutate.create_raid_array(["/dev/md0", "/dev/md1"], "0")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.source_array_not_stable")

    def test_rejects_raid5_built_from_arrays_as_an_unrecognized_nested_topology(self):
        # RAID4/5/6/10 is never the OUTER level in any real nested-RAID
        # topology (RAID10/50/60 are always 0-or-1-outer) - only
        # blocked when a selected device is itself an array; RAID5 from
        # plain raw disks is unaffected.
        arrays = [
            {"path": "/dev/md0", "level": "raid1", "transport": "raid", "fstype": None, "mounted": False, "is_raid_member": False, "is_syncing": False, "is_degraded": False},
            {"path": "/dev/md1", "level": "raid1", "transport": "raid", "fstype": None, "mounted": False, "is_raid_member": False, "is_syncing": False, "is_degraded": False},
            {"path": "/dev/md2", "level": "raid1", "transport": "raid", "fstype": None, "mounted": False, "is_raid_member": False, "is_syncing": False, "is_degraded": False},
        ]
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=[]), \
             mock.patch.object(raid_mutate.disk_mutate, "list_manageable_raid_arrays", return_value=arrays):
            result = raid_mutate.create_raid_array(["/dev/md0", "/dev/md1", "/dev/md2"], "5")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.nested_outer_level_must_be_0_or_1")

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value="/sbin/mdadm")
    @mock.patch.object(raid_mutate.system_tools, "run")
    def test_still_allows_raid1_over_stable_arrays(self, mock_run, mock_find):
        mock_run.return_value = (0, "", "")
        arrays = [
            {"path": "/dev/md0", "level": "raid0", "transport": "raid", "fstype": None, "mounted": False, "is_raid_member": False, "is_syncing": False, "is_degraded": False},
            {"path": "/dev/md1", "level": "raid0", "transport": "raid", "fstype": None, "mounted": False, "is_raid_member": False, "is_syncing": False, "is_degraded": False},
        ]
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=[]), \
             mock.patch.object(raid_mutate.disk_mutate, "list_manageable_raid_arrays", return_value=arrays):
            result = raid_mutate.create_raid_array(["/dev/md0", "/dev/md1"], "1")
        self.assertTrue(result["success"])

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value=None)
    def test_detach_reports_missing_mdadm_tool(self, mock_find):
        result = raid_mutate.detach_member("md0", "/dev/sdb")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "system.tool_missing")

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value="/sbin/mdadm")
    @mock.patch.object(raid_mutate.system_tools, "run")
    def test_fails_then_removes_the_device_then_zeroes_its_superblock(self, mock_run, mock_find):
        # Real report: after Detach, the freed disk still showed up as
        # linux_raid_member (its old superblock was never cleared) and
        # was invisible to Repair's free-disk picker as a result - the
        # only way back in was a separate, non-obvious manual Wipe
        # first. Zeroing it here as part of detach itself closes that
        # gap - the disk comes back genuinely free immediately.
        mock_run.return_value = (0, "", "")
        result = raid_mutate.detach_member("md0", "/dev/sdb")
        self.assertTrue(result["success"])
        mock_run.assert_any_call(["/sbin/mdadm", "--manage", "/dev/md0", "--fail", "/dev/sdb"], timeout=30)
        mock_run.assert_any_call(["/sbin/mdadm", "--manage", "/dev/md0", "--remove", "/dev/sdb"], timeout=30)
        mock_run.assert_any_call(["/sbin/mdadm", "--zero-superblock", "/dev/sdb"], timeout=30)
        self.assertNotIn("warnings", result)

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value="/sbin/mdadm")
    @mock.patch.object(raid_mutate.system_tools, "run")
    def test_tolerates_fail_no_op_but_not_remove_failure(self, mock_run, mock_find):
        # --fail can legitimately no-op (device already gone/marked
        # failed) - only --remove actually failing should be an error.
        mock_run.side_effect = [(1, "", "mdadm: set device faulty failed"), (0, "", ""), (0, "", "")]
        result = raid_mutate.detach_member("md0", "/dev/sdb")
        self.assertTrue(result["success"])

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value="/sbin/mdadm")
    @mock.patch.object(raid_mutate.system_tools, "run")
    def test_a_superblock_zero_failure_is_a_warning_not_a_failure(self, mock_run, mock_find):
        # --remove already succeeded (the part that actually matters) -
        # a stale-superblock cleanup failing afterward must not make
        # the whole detach look like it failed.
        mock_run.side_effect = [(0, "", ""), (0, "", ""), (1, "", "mdadm: Unrecognised md component device")]
        result = raid_mutate.detach_member("md0", "/dev/sdb")
        self.assertTrue(result["success"])
        self.assertEqual(len(result["warnings"]), 1)
        self.assertEqual(result["warnings"][0]["code"], "raid.zero_superblock_failed")
        self.assertEqual(result["warnings"][0]["context"]["device"], "/dev/sdb")

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value="/sbin/mdadm")
    @mock.patch.object(raid_mutate.system_tools, "run")
    def test_surfaces_remove_failure(self, mock_run, mock_find):
        mock_run.side_effect = [(0, "", ""), (1, "", "mdadm: hot remove failed for /dev/sdb: Device or resource busy")]
        result = raid_mutate.detach_member("md0", "/dev/sdb")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "system.command_failed")

    def test_rejects_detach_on_a_non_redundant_level(self):
        # The actual real-world failure this guards against: mdadm can
        # never hot-remove a live member from RAID0/linear (no
        # degraded state to fall back to) - it always fails with
        # "Device or resource busy". Caught up front with a clear,
        # actionable error instead of forwarding that raw mdadm text.
        raid0 = {"name": "md0", "level": "raid0"}
        with mock.patch.object(raid_mutate.monitor, "get_raid_arrays", return_value=[raid0]):
            result = raid_mutate.detach_member("md0", "/dev/sdb")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.no_redundancy")

    def test_rejects_detach_on_linear(self):
        linear = {"name": "md0", "level": "linear"}
        with mock.patch.object(raid_mutate.monitor, "get_raid_arrays", return_value=[linear]):
            result = raid_mutate.detach_member("md0", "/dev/sdb")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.no_redundancy")

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value="/sbin/mdadm")
    @mock.patch.object(raid_mutate.system_tools, "run")
    def test_still_allows_detach_on_a_redundant_level(self, mock_run, mock_find):
        mock_run.return_value = (0, "", "")
        raid1 = {"name": "md0", "level": "raid1"}
        with mock.patch.object(raid_mutate.monitor, "get_raid_arrays", return_value=[raid1]):
            result = raid_mutate.detach_member("md0", "/dev/sdb")
        self.assertTrue(result["success"])


class TestAddMember(unittest.TestCase):
    def test_rejects_a_device_this_tool_does_not_manage(self):
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=FREE_DISKS):
            result = raid_mutate.add_member("md0", "/dev/sdzz")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.unknown_device")

    def test_rejects_a_device_that_is_not_free(self):
        disks = [dict(d) for d in FREE_DISKS]
        disks[0]["fstype"] = "ext4"
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=disks):
            result = raid_mutate.add_member("md0", "/dev/sdb")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.device_not_free")

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value=None)
    def test_reports_missing_mdadm_tool(self, mock_find):
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=FREE_DISKS):
            result = raid_mutate.add_member("md0", "/dev/sdb")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "system.tool_missing")

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value="/sbin/mdadm")
    @mock.patch.object(raid_mutate.system_tools, "run")
    def test_adds_the_device(self, mock_run, mock_find):
        mock_run.return_value = (0, "", "")
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=FREE_DISKS):
            result = raid_mutate.add_member("md0", "/dev/sdb")
        self.assertTrue(result["success"])
        mock_run.assert_called_once_with(["/sbin/mdadm", "--manage", "/dev/md0", "--add", "/dev/sdb"], timeout=30)

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value="/sbin/mdadm")
    @mock.patch.object(raid_mutate.system_tools, "run")
    def test_surfaces_add_failure(self, mock_run, mock_find):
        mock_run.return_value = (1, "", "mdadm: add new device failed for /dev/sdb: Invalid argument")
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=FREE_DISKS):
            result = raid_mutate.add_member("md0", "/dev/sdb")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "system.command_failed")

    def test_rejects_repair_on_a_non_redundant_level(self):
        raid0 = {"name": "md0", "level": "raid0"}
        with mock.patch.object(raid_mutate.monitor, "get_raid_arrays", return_value=[raid0]), \
             mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=FREE_DISKS):
            result = raid_mutate.add_member("md0", "/dev/sdb")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.no_redundancy")


class TestDeleteRaidArray(unittest.TestCase):
    ARR = {
        "name": "md0",
        "path": "/dev/md0",
        "devices": [
            {"device": "/dev/sdb", "role": "0"},
            {"device": "/dev/sdc", "role": "1"},
        ],
    }

    def test_rejects_unknown_array(self):
        with mock.patch.object(raid_mutate.monitor, "get_raid_arrays", return_value=[]):
            result = raid_mutate.delete_raid_array("md0")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.unknown_array")

    def test_rejects_a_still_mounted_array(self):
        with mock.patch.object(raid_mutate.monitor, "get_raid_arrays", return_value=[self.ARR]), \
             mock.patch.object(raid_mutate.disk_mutate, "list_manageable_raid_arrays", return_value=[{"name": "md0", "mounted": True}]):
            result = raid_mutate.delete_raid_array("md0")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "raid.still_mounted")

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value=None)
    def test_reports_missing_mdadm_tool(self, mock_find):
        with mock.patch.object(raid_mutate.monitor, "get_raid_arrays", return_value=[self.ARR]), \
             mock.patch.object(raid_mutate.disk_mutate, "list_manageable_raid_arrays", return_value=[{"name": "md0", "mounted": False}]):
            result = raid_mutate.delete_raid_array("md0")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "system.tool_missing")

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value="/sbin/mdadm")
    @mock.patch.object(raid_mutate.system_tools, "run")
    def test_stops_array_and_zeroes_every_member(self, mock_run, mock_find):
        mock_run.return_value = (0, "", "")
        with mock.patch.object(raid_mutate.monitor, "get_raid_arrays", return_value=[self.ARR]), \
             mock.patch.object(raid_mutate.disk_mutate, "list_manageable_raid_arrays", return_value=[{"name": "md0", "mounted": False}]), \
             mock.patch.object(raid_mutate.disk_labels, "set_label") as mock_set_label:
            result = raid_mutate.delete_raid_array("md0")
        self.assertTrue(result["success"])
        self.assertEqual(result["members"], ["/dev/sdb", "/dev/sdc"])
        mock_run.assert_any_call(["/sbin/mdadm", "--stop", "/dev/md0"], timeout=30)
        mock_run.assert_any_call(["/sbin/mdadm", "--zero-superblock", "/dev/sdb"], timeout=30)
        mock_run.assert_any_call(["/sbin/mdadm", "--zero-superblock", "/dev/sdc"], timeout=30)
        mock_set_label.assert_called_once_with("md0", "")

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value="/sbin/mdadm")
    @mock.patch.object(raid_mutate.system_tools, "run")
    def test_surfaces_stop_failure(self, mock_run, mock_find):
        mock_run.return_value = (1, "", "mdadm: Cannot get exclusive access to /dev/md0")
        with mock.patch.object(raid_mutate.monitor, "get_raid_arrays", return_value=[self.ARR]), \
             mock.patch.object(raid_mutate.disk_mutate, "list_manageable_raid_arrays", return_value=[{"name": "md0", "mounted": False}]):
            result = raid_mutate.delete_raid_array("md0")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "system.command_failed")

    @mock.patch.object(raid_mutate.system_tools, "find_binary", return_value="/sbin/mdadm")
    @mock.patch.object(raid_mutate.system_tools, "run")
    def test_a_single_member_zero_superblock_failure_is_a_warning_not_a_failure(self, mock_run, mock_find):
        # --stop already succeeded (the part that actually matters) -
        # one member's zero-superblock failing must not make the whole
        # operation look like it failed.
        mock_run.side_effect = [(0, "", ""), (1, "", "mdadm: Unrecognised md component device"), (0, "", "")]
        with mock.patch.object(raid_mutate.monitor, "get_raid_arrays", return_value=[self.ARR]), \
             mock.patch.object(raid_mutate.disk_mutate, "list_manageable_raid_arrays", return_value=[{"name": "md0", "mounted": False}]), \
             mock.patch.object(raid_mutate.disk_labels, "set_label"):
            result = raid_mutate.delete_raid_array("md0")
        self.assertTrue(result["success"])
        self.assertEqual(len(result["warnings"]), 1)
        self.assertEqual(result["warnings"][0]["code"], "raid.zero_superblock_failed")
        self.assertEqual(result["warnings"][0]["context"]["device"], "/dev/sdb")


if __name__ == "__main__":
    unittest.main()


class TestCreateOptions(unittest.TestCase):
    def _create(self, devices, level, **kw):
        with mock.patch.object(raid_mutate.system_tools, "find_binary", return_value="/sbin/mdadm"), \
             mock.patch.object(raid_mutate.system_tools, "run", return_value=(0, "", "")) as mock_run, \
             mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=FREE_DISKS), \
             mock.patch.object(raid_mutate.disk_mutate, "list_manageable_raid_arrays", return_value=[]), \
             mock.patch.object(raid_mutate.monitor, "get_raid_arrays", return_value=[]):
            result = raid_mutate.create_raid_array(devices, level, **kw)
        return result, mock_run

    def test_spare_and_bitmap_land_in_the_command(self):
        result, mock_run = self._create(["/dev/sdb", "/dev/sdc", "/dev/sdd"], "5", spares=["/dev/sde"], bitmap=True)
        self.assertTrue(result["success"])
        cmd = mock_run.call_args[0][0]
        self.assertIn("--raid-devices=3", cmd)
        self.assertIn("--spare-devices=1", cmd)
        self.assertIn("--bitmap=internal", cmd)
        self.assertEqual(cmd[-4:], ["/dev/sdb", "/dev/sdc", "/dev/sdd", "/dev/sde"])

    def test_no_spare_flag_without_spares(self):
        _, mock_run = self._create(["/dev/sdb", "/dev/sdc"], "1")
        cmd = mock_run.call_args[0][0]
        self.assertFalse(any(a.startswith("--spare-devices") or a.startswith("--bitmap") for a in cmd))

    def test_raid0_rejects_spares(self):
        result, _ = self._create(["/dev/sdb", "/dev/sdc"], "0", spares=["/dev/sdd"])
        self.assertEqual(result["error_code"], "raid.spare_not_supported")

    def test_raid0_rejects_bitmap(self):
        result, _ = self._create(["/dev/sdb", "/dev/sdc"], "0", bitmap=True)
        self.assertEqual(result["error_code"], "raid.bitmap_not_supported")

    def test_a_disk_cannot_be_both_member_and_spare(self):
        result, _ = self._create(["/dev/sdb", "/dev/sdc"], "1", spares=["/dev/sdc"])
        self.assertEqual(result["error_code"], "raid.duplicate_device")

    def test_a_spare_must_be_a_free_disk_too(self):
        busy = [dict(FREE_DISKS[0]), dict(FREE_DISKS[1]), dict(FREE_DISKS[2], fstype="ext4")]
        with mock.patch.object(raid_mutate.disk_mutate, "list_manageable_disks", return_value=busy), \
             mock.patch.object(raid_mutate.disk_mutate, "list_manageable_raid_arrays", return_value=[]):
            result = raid_mutate.create_raid_array(["/dev/sdb", "/dev/sdc"], "1", spares=["/dev/sdd"])
        self.assertEqual(result["error_code"], "raid.device_not_free")


class TestPersistConfig(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conf = os.path.join(self.tmp.name, "mdadm", "mdadm.conf")
        patcher = mock.patch.object(raid_mutate, "MDADM_CONF", self.conf)
        patcher.start()
        self.addCleanup(patcher.stop)

    SCAN = "ARRAY /dev/md0 metadata=1.2 name=nas:0 UUID=aaaa:bbbb:cccc:dddd\n"

    def _run_persist(self, scan=SCAN, scan_code=0, initramfs_code=0, have_initramfs=True):
        def fake_find(name):
            return {"mdadm": "/sbin/mdadm", "update-initramfs": "/usr/sbin/update-initramfs" if have_initramfs else None}[name]

        def fake_run(cmd, timeout=0, **kw):
            if cmd[1:] == ["--detail", "--scan"]:
                return (scan_code, scan, "boom" if scan_code else "")
            return (initramfs_code, "", "initramfs err" if initramfs_code else "")

        with mock.patch.object(raid_mutate.system_tools, "find_binary", side_effect=fake_find), \
             mock.patch.object(raid_mutate.system_tools, "run", side_effect=fake_run) as mock_run:
            warnings = raid_mutate.persist_config()
        return warnings, mock_run

    def test_creates_the_file_and_refreshes_initramfs(self):
        warnings, mock_run = self._run_persist()
        self.assertEqual(warnings, [])
        with open(self.conf) as fh:
            self.assertIn("ARRAY /dev/md0 metadata=1.2 name=nas:0 UUID=aaaa:bbbb:cccc:dddd", fh.read())
        self.assertEqual(mock_run.call_args[0][0], ["/usr/sbin/update-initramfs", "-u"])

    def test_keeps_other_lines_and_replaces_old_array_lines(self):
        os.makedirs(os.path.dirname(self.conf))
        with open(self.conf, "w") as fh:
            fh.write("DEVICE partitions\nMAILADDR root\nARRAY /dev/md9 UUID=old\n")
        self._run_persist()
        with open(self.conf) as fh:
            text = fh.read()
        self.assertIn("DEVICE partitions", text)
        self.assertIn("MAILADDR root", text)
        self.assertNotIn("md9", text)
        self.assertEqual(text.count("ARRAY"), 1)

    def test_deleting_the_last_array_clears_its_line(self):
        os.makedirs(os.path.dirname(self.conf))
        with open(self.conf, "w") as fh:
            fh.write("MAILADDR root\nARRAY /dev/md0 UUID=gone\n")
        self._run_persist(scan="")
        with open(self.conf) as fh:
            text = fh.read()
        self.assertNotIn("ARRAY", text)
        self.assertIn("MAILADDR root", text)

    def test_scan_failure_is_a_warning_and_leaves_the_file_alone(self):
        os.makedirs(os.path.dirname(self.conf))
        with open(self.conf, "w") as fh:
            fh.write("ARRAY /dev/md0 UUID=keep\n")
        warnings, _ = self._run_persist(scan_code=1)
        self.assertEqual(warnings[0]["code"], "raid.persist_scan_failed")
        with open(self.conf) as fh:
            self.assertIn("UUID=keep", fh.read())

    def test_initramfs_failure_is_a_warning(self):
        warnings, _ = self._run_persist(initramfs_code=1)
        self.assertEqual([w["code"] for w in warnings], ["raid.initramfs_failed"])

    def test_missing_update_initramfs_is_skipped_silently(self):
        warnings, _ = self._run_persist(have_initramfs=False)
        self.assertEqual(warnings, [])

    def test_unwritable_conf_is_a_warning(self):
        with mock.patch.object(raid_mutate.os, "makedirs", side_effect=PermissionError("denied")):
            warnings, _ = self._run_persist()
        self.assertEqual(warnings[0]["code"], "raid.persist_write_failed")
