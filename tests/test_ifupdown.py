import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from nas_monitor import ifupdown, network_mutate  # noqa: E402

MAIN = """# loopback
auto lo
iface lo inet loopback

# the NAS NIC
allow-hotplug ens18
iface ens18 inet dhcp
    dns-search lan
    mtu 1500

iface ens18 inet6 auto

source /etc/network/interfaces.d/*
"""


class IfupdownCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.main = os.path.join(self.tmp, "interfaces")
        self.resolv = os.path.join(self.tmp, "resolv.conf")
        with open(self.main, "w") as fh:
            fh.write(MAIN)
        with open(self.resolv, "w") as fh:
            fh.write("search lan\nnameserver 9.9.9.9\n")
        self.patches = [
            mock.patch.object(ifupdown, "INTERFACES_FILE", self.main),
            mock.patch.object(ifupdown, "RESOLV_CONF", self.resolv),
            mock.patch("nas_monitor.ifupdown.system_tools.find_binary", side_effect=lambda n: None if n == "resolvconf" else f"/sbin/{n}"),
            mock.patch("nas_monitor.network_mutate.state_store.STATE_DIR", self.tmp),
        ]
        for p in self.patches:
            p.start()
        self.calls = []

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)
        network_mutate._active_timer = None

    def read(self, path):
        return open(path).read()

    def fake_run(self, fail_ifup_times=0):
        state = {"ifup": 0}

        def run(cmd, *a, **kw):
            self.calls.append((os.path.basename(cmd[0]), cmd[1:], self.read(self.main)))
            if os.path.basename(cmd[0]) == "ifup":
                state["ifup"] += 1
                if state["ifup"] <= fail_ifup_times:
                    return 1, "", "ifup: failed"
            return 0, "", ""
        return run


class TestParsing(IfupdownCase):
    def test_finds_inet_stanza_not_inet6(self):
        st = ifupdown.find_stanza("ens18")
        self.assertEqual(st["method"], "dhcp")
        self.assertEqual(st["lines"][0], "iface ens18 inet dhcp")
        self.assertEqual(len(st["lines"]), 3)  # header + dns-search + mtu, trailing blank excluded

    def test_unknown_interface(self):
        self.assertIsNone(ifupdown.find_stanza("eth9"))

    def test_follows_source_directory_files(self):
        d = os.path.join(self.tmp, "interfaces.d")
        os.makedirs(d)
        with open(os.path.join(d, "extra"), "w") as fh:
            fh.write("auto eth5\niface eth5 inet static\n    address 10.0.0.2/24\n")
        with open(self.main, "a") as fh:
            fh.write(f"source-directory {d}\n")
        st = ifupdown.find_stanza("eth5")
        self.assertEqual(st["path"], os.path.join(d, "extra"))

    def test_dns_servers_from_stanza(self):
        with open(self.main, "w") as fh:
            fh.write("iface ens18 inet static\n    address 1.2.3.4/24\n    dns-nameservers 1.1.1.1 8.8.8.8\n")
        self.assertEqual(ifupdown.dns_servers("ens18"), ["1.1.1.1", "8.8.8.8"])


class TestApply(IfupdownCase):
    def test_apply_rewrites_only_that_stanza_and_keeps_other_options(self):
        snap = ifupdown.snapshot("ens18")
        with mock.patch("nas_monitor.ifupdown.system_tools.run", side_effect=self.fake_run()):
            res = ifupdown.apply_static("ens18", "192.168.0.50", 24, "192.168.0.1", ["1.1.1.1"], snap)
        self.assertTrue(res["success"])
        text = self.read(self.main)
        self.assertIn("iface ens18 inet static\n    address 192.168.0.50/24\n    gateway 192.168.0.1\n    dns-nameservers 1.1.1.1\n", text)
        self.assertIn("    dns-search lan", text)
        self.assertIn("    mtu 1500", text)
        self.assertNotIn("inet dhcp", text)
        # everything else untouched
        self.assertIn("# loopback\nauto lo\niface lo inet loopback", text)
        self.assertIn("iface ens18 inet6 auto", text)
        self.assertIn("source /etc/network/interfaces.d/*", text)

    def test_ifdown_runs_before_the_file_changes_and_ifup_after(self):
        snap = ifupdown.snapshot("ens18")
        with mock.patch("nas_monitor.ifupdown.system_tools.run", side_effect=self.fake_run()):
            ifupdown.apply_static("ens18", "192.168.0.50", 24, "192.168.0.1", [], snap)
        names = [c[0] for c in self.calls]
        self.assertEqual(names, ["ifdown", "ifup"])
        self.assertIn("inet dhcp", self.calls[0][2])      # ifdown saw the OLD config
        self.assertIn("192.168.0.50", self.calls[1][2])   # ifup saw the NEW one

    def test_resolv_conf_updated_when_plain_file(self):
        snap = ifupdown.snapshot("ens18")
        with mock.patch("nas_monitor.ifupdown.system_tools.run", side_effect=self.fake_run()):
            ifupdown.apply_static("ens18", "192.168.0.50", 24, "192.168.0.1", ["1.1.1.1", "8.8.8.8"], snap)
        self.assertEqual(self.read(self.resolv), "search lan\nnameserver 1.1.1.1\nnameserver 8.8.8.8\n")

    def test_resolv_conf_untouched_with_resolvconf_installed(self):
        with mock.patch("nas_monitor.ifupdown.system_tools.find_binary", return_value="/sbin/x"):
            snap = ifupdown.snapshot("ens18")
            self.assertNotIn(self.resolv, snap["files"])

    def test_failed_ifup_restores_original_files(self):
        snap = ifupdown.snapshot("ens18")
        with mock.patch("nas_monitor.ifupdown.system_tools.run", side_effect=self.fake_run(fail_ifup_times=1)):
            res = ifupdown.apply_static("ens18", "192.168.0.50", 24, "192.168.0.1", ["1.1.1.1"], snap)
        self.assertFalse(res["success"])
        self.assertEqual(res["error_code"], "system.command_failed")
        self.assertEqual(self.read(self.main), MAIN)
        self.assertEqual(self.read(self.resolv), "search lan\nnameserver 9.9.9.9\n")
        self.assertEqual([c[0] for c in self.calls], ["ifdown", "ifup", "ifdown", "ifup"])


class TestRequestIpChange(IfupdownCase):
    def setUp(self):
        super().setUp()
        p = mock.patch("nas_monitor.network_mutate.network.detect_backend", return_value="ifupdown")
        p.start()
        self.patches.append(p)

    def test_apply_then_auto_revert_restores_file(self):
        with mock.patch("nas_monitor.ifupdown.system_tools.run", side_effect=self.fake_run()):
            res = network_mutate.request_ip_change("ens18", "192.168.0.50", 24, "192.168.0.1", ["1.1.1.1"])
            self.assertTrue(res["success"])
            network_mutate._active_timer.cancel()
            pending = network_mutate.get_pending_change()
            self.assertEqual(pending["backend"], "ifupdown")
            self.assertIn("inet static", self.read(self.main))
            network_mutate._revert_if_still_pending(res["token"])
        self.assertEqual(self.read(self.main), MAIN)
        self.assertIsNone(network_mutate.get_pending_change())

    def test_confirm_keeps_new_config(self):
        with mock.patch("nas_monitor.ifupdown.system_tools.run", side_effect=self.fake_run()):
            res = network_mutate.request_ip_change("ens18", "192.168.0.50", 24, "192.168.0.1", [])
            network_mutate._active_timer.cancel()
            self.assertTrue(network_mutate.confirm_change(res["token"])["success"])
            network_mutate._revert_if_still_pending(res["token"])  # timer firing late must do nothing
        self.assertIn("192.168.0.50", self.read(self.main))

    def test_unknown_interface_rejected(self):
        res = network_mutate.request_ip_change("eth9", "192.168.0.50", 24, "192.168.0.1", [])
        self.assertEqual(res["error_code"], "network.ifupdown_iface_not_found")

    def test_manual_stanza_rejected_and_nothing_written(self):
        with open(self.main, "w") as fh:
            fh.write("iface enp1s0 inet manual\n")
        res = network_mutate.request_ip_change("enp1s0", "192.168.0.50", 24, "192.168.0.1", [])
        self.assertEqual(res["error_code"], "network.ifupdown_manual_unsupported")
        self.assertEqual(self.read(self.main), "iface enp1s0 inet manual\n")
        self.assertIsNone(network_mutate.get_pending_change())

    def test_failed_apply_leaves_no_pending_change(self):
        with mock.patch("nas_monitor.ifupdown.system_tools.run", side_effect=self.fake_run(fail_ifup_times=1)):
            res = network_mutate.request_ip_change("ens18", "192.168.0.50", 24, "192.168.0.1", [])
        self.assertFalse(res["success"])
        self.assertIsNone(network_mutate.get_pending_change())
        self.assertEqual(self.read(self.main), MAIN)


if __name__ == "__main__":
    unittest.main()
