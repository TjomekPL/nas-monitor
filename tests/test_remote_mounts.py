"""Remote mounts (SMB / NFS / SSHFS): validation, the managed fstab block,
credentials handling, create / update / delete / mount / unmount, the API
routes and the alert condition."""
from __future__ import annotations

import os
import stat

import pytest

from nas_monitor import remote_mounts as rm
from nas_monitor import state_store

SMB = {"name": "Backup NAS", "protocol": "smb", "host": "nasty", "remote_path": "backup",
       "mountpoint": "/mnt/backup", "smb_user": "tomek", "password": "s3cret pass", "smb_domain": "", "smb_version": "auto"}
NFS = {"name": "Export", "protocol": "nfs", "host": "192.168.0.7", "remote_path": "/export/data", "mountpoint": "/mnt/export"}
SSH = {"name": "Remote SSH", "protocol": "sshfs", "host": "box", "remote_path": "/home/u/data", "mountpoint": "/mnt/ssh",
       "ssh_user": "u", "ssh_port": 2222}


class FakeBox:
    """Stands in for mount/umount/df and /proc/self/mountinfo."""

    def __init__(self, tmp):
        self.mountinfo = tmp / "mountinfo"
        self.mountinfo.write_text("")
        self.calls: list[list[str]] = []
        self.mount_fails = False
        self.umount_fails = False

    def points(self):
        return [line.split()[4] for line in self.mountinfo.read_text().splitlines() if line.strip()]

    def set_points(self, points):
        self.mountinfo.write_text("".join(f"1 2 0:1 / {p.replace(' ', chr(92) + '040')} rw - cifs x rw\n" for p in points))

    def run(self, cmd, timeout=8, input_text=None, extra_env=None):
        self.calls.append(list(cmd))
        name = os.path.basename(cmd[0])
        if name == "mount":
            if self.mount_fails:
                return 32, "", "mount error(113): Host is down"
            self.set_points(self.points() + [cmd[1]])
            return 0, "", ""
        if name == "umount":
            if self.umount_fails:
                return 32, "", "target is busy"
            self.set_points([p for p in self.points() if p != cmd[1]])
            return 0, "", ""
        if name == "df":
            return 0, "Filesystem 1024-blocks Used Available Capacity Mounted on\nx 1000 250 750 25% /m\n", ""
        return 0, "", ""


@pytest.fixture
def box(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, "STATE_DIR", str(tmp_path / "state"))
    os.makedirs(state_store.STATE_DIR, exist_ok=True)
    fstab = tmp_path / "fstab"
    fstab.write_text("UUID=abc / ext4 defaults 0 1\n/dev/sdb1 /srv/data ext4 defaults,nofail 0 2\n")
    monkeypatch.setattr(rm, "FSTAB_PATH", str(fstab))
    monkeypatch.setattr(rm, "FSTAB_BACKUP", str(tmp_path / "fstab.bak"))
    fake = FakeBox(tmp_path)
    monkeypatch.setattr(rm, "MOUNTINFO_PATH", str(fake.mountinfo))
    monkeypatch.setattr(rm.system_tools, "run", fake.run)
    monkeypatch.setattr(rm.system_tools, "find_binary", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(rm, "_ssh_key_path", lambda user: "/home/nas-sync/.ssh/id_ed25519" if user == "nas-sync" else None)
    # mount points are created below tmp, not below the real /mnt
    real_prepare = rm._prepare_mountpoint
    root = tmp_path / "mnt"

    def prepare(mountpoint):
        return real_prepare(mountpoint) if False else _prepare(mountpoint, root)

    def _prepare(mountpoint, base):
        os.makedirs(base / mountpoint.lstrip("/"), exist_ok=True)
        return None
    monkeypatch.setattr(rm, "_prepare_mountpoint", prepare)
    monkeypatch.setattr(rm, "_rmdir_if_empty", lambda p: None)
    fake.fstab = fstab
    return fake


def ids():
    return [m["id"] for m in rm._load()]


# --------------------------------------------------------------------------
# validation
# --------------------------------------------------------------------------


@pytest.mark.parametrize("patch,field", [
    ({"name": ""}, "name"), ({"name": "x" * 41}, "name"), ({"protocol": "ftp"}, "protocol"),
    ({"host": "bad host"}, "host"), ({"host": "-oProxyCommand=x"}, "host"), ({"host": ""}, "host"),
    ({"remote_path": "a/../b"}, "remote_path"), ({"remote_path": ""}, "remote_path"), ({"remote_path": "bad,share"}, "remote_path"),
    ({"read_only": "yes"}, "read_only"), ({"smb_version": "9.9"}, "smb_version"), ({"smb_user": "a,b"}, "smb_user"),
    ({"password": "a\nb"}, "password"),
])
def test_invalid_smb_fields_are_rejected(box, patch, field):
    r = rm.create({**SMB, **patch})
    assert r["success"] is False and r["error_code"] == "remote_mounts.invalid_value" and r["error_context"]["field"] == field
    assert rm._load() == []


@pytest.mark.parametrize("mountpoint", [
    "/etc/x", "/mnt", "/mnt/", "/mnt/../etc", "/mnt/a b", "mnt/x", "/srv", "/mnt/a//b", "/mnt/x;rm", "/tmp/x",
])
def test_invalid_mountpoints(box, mountpoint):
    r = rm.create({**SMB, "mountpoint": mountpoint})
    assert r["success"] is False and r["error_code"] == "remote_mounts.invalid_mountpoint"


@pytest.mark.parametrize("data,field", [
    ({"remote_path": "relative"}, "remote_path"), ({"remote_path": "/a b"}, "remote_path"), ({"remote_path": "/a/../b"}, "remote_path"),
])
def test_invalid_nfs_paths(box, data, field):
    assert rm.create({**NFS, **data})["error_context"]["field"] == field


def test_sshfs_fields_and_key_requirement(box):
    assert rm.create({**SSH, "ssh_user": "bad user"})["error_context"]["field"] == "ssh_user"
    assert rm.create({**SSH, "ssh_port": 70000})["error_context"]["field"] == "ssh_port"
    assert rm.create({**SSH, "ssh_port": True})["error_context"]["field"] == "ssh_port"
    r = rm.create({**SSH, "ssh_key_user": "nobody"})
    assert r["error_code"] == "remote_mounts.no_ssh_key"
    assert rm._load() == []


def test_duplicate_name_mountpoint_and_overlap(box):
    assert rm.create(SMB)["success"]
    assert rm.create({**NFS, "name": "backup nas"})["error_code"] == "remote_mounts.name_taken"
    assert rm.create({**NFS, "mountpoint": "/mnt/backup"})["error_code"] == "remote_mounts.mountpoint_taken"
    assert rm.create({**NFS, "mountpoint": "/mnt/backup/inner"})["error_code"] == "remote_mounts.mountpoint_overlaps"
    assert rm.create({**NFS, "mountpoint": "/mnt/backupx"})["success"]  # sibling with a shared prefix is fine


# --------------------------------------------------------------------------
# fstab
# --------------------------------------------------------------------------


def record(**kw):
    base = {"id": "0123456789ab", "name": "n", "protocol": "nfs", "host": "h", "remote_path": "/e", "mountpoint": "/mnt/e",
            "read_only": False, "auto": True}
    base.update(kw)
    return base


def test_fstab_line_nfs_is_nonblocking():
    line = rm.fstab_line(record())
    fields = line.split()
    assert fields[:3] == ["h:/e", "/mnt/e", "nfs"] and fields[4:] == ["0", "0"]
    opts = fields[3].split(",")
    for needed in ("nofail", "_netdev", "x-systemd.mount-timeout=15", "soft", "rw"):
        assert needed in opts
    assert "noauto" not in opts


def test_fstab_line_manual_and_readonly():
    opts = rm.fstab_line(record(auto=False, read_only=True)).split()[3].split(",")
    assert "noauto" in opts and "ro" in opts and "rw" not in opts


def test_fstab_line_smb_uses_credentials_file_never_the_password(box):
    line = rm.fstab_line(record(protocol="smb", host="nasty", remote_path="my share/sub", smb_user="tomek", smb_version="3.0", smb_domain=""))
    assert line.startswith("//nasty/my\\040share/sub /mnt/e cifs ")
    assert "credentials=" in line and "vers=3.0" in line and "password" not in line.replace("credentials", "")


def test_fstab_line_smb_guest():
    line = rm.fstab_line(record(protocol="smb", smb_user="", remote_path="pub"))
    assert "guest" in line.split()[3].split(",") and "credentials=" not in line


def test_fstab_line_sshfs(box):
    line = rm.fstab_line(record(protocol="sshfs", ssh_user="u", ssh_port=2222, ssh_key_user="nas-sync", remote_path="/d"))
    assert line.startswith("u@h:/d /mnt/e fuse.sshfs ")
    opts = line.split()[3]
    for needed in ("IdentityFile=/home/nas-sync/.ssh/id_ed25519", "port=2222", "BatchMode=yes", "reconnect", "nofail"):
        assert needed in opts
    assert "StrictHostKeyChecking=no" not in opts


def test_block_is_managed_and_the_rest_of_fstab_untouched(box):
    original = box.fstab.read_text()
    rm.create(SMB)
    rm.create(NFS)
    text = box.fstab.read_text()
    assert text.startswith(original.rstrip("\n"))
    assert text.count(rm.BLOCK_BEGIN) == 1 and text.count(rm.BLOCK_END) == 1
    assert text.count(" cifs ") == 1 and text.count(" nfs ") == 1
    assert os.path.exists(rm.FSTAB_BACKUP)
    assert open(rm.FSTAB_BACKUP).read() == original


def test_block_removed_when_last_mount_is_deleted_and_fstab_is_back_to_original(box):
    original = box.fstab.read_text()
    mount_id = rm.create(SMB)["id"]
    assert rm.delete(mount_id)["success"]
    assert box.fstab.read_text().strip() == original.strip()
    assert rm.BLOCK_BEGIN not in box.fstab.read_text()


def test_write_fstab_is_idempotent(box):
    rm.create(NFS)
    before = box.fstab.read_text()
    assert rm.write_fstab(rm._load())["success"]
    assert box.fstab.read_text() == before


# --------------------------------------------------------------------------
# create / mount
# --------------------------------------------------------------------------


def test_create_smb_writes_credentials_0600_and_mounts(box):
    r = rm.create(SMB)
    assert r["success"] and r["mounted"] is True and "mount_error" not in r
    creds = rm._creds_path(r["id"])
    assert stat.S_IMODE(os.stat(creds).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(os.path.dirname(creds)).st_mode) == 0o700
    assert open(creds).read() == "username=tomek\npassword=s3cret pass\n"
    assert "s3cret" not in box.fstab.read_text()
    assert "s3cret" not in open(os.path.join(state_store.STATE_DIR, rm.CONFIG_FILE)).read()
    assert ["/usr/bin/mount", "/mnt/backup"] in box.calls
    assert not any("s3cret" in " ".join(c) for c in box.calls)


def test_create_keeps_the_record_when_the_remote_is_down(box):
    box.mount_fails = True
    r = rm.create(NFS)
    assert r["success"] is True and r["mounted"] is False
    assert r["mount_error"]["error_code"] == "remote_mounts.mount_failed"
    assert "Host is down" in r["mount_error"]["error_context"]["detail"]
    assert len(rm._load()) == 1 and "nfs" in box.fstab.read_text()


def test_mount_and_unmount(box):
    box.mount_fails = True
    mount_id = rm.create(NFS)["id"]
    box.mount_fails = False
    assert rm.mount(mount_id)["success"] and rm.is_mounted(rm.get_mount(mount_id))
    assert rm.mount(mount_id)["success"]  # already mounted: no second mount call
    assert sum(1 for c in box.calls if os.path.basename(c[0]) == "mount") == 2
    assert rm.unmount(mount_id)["success"] and not rm.is_mounted(rm.get_mount(mount_id))


def test_unmount_busy(box):
    mount_id = rm.create(NFS)["id"]
    box.umount_fails = True
    r = rm.unmount(mount_id)
    assert r["error_code"] == "remote_mounts.unmount_failed" and "busy" in r["error_context"]["detail"]


def test_unknown_id(box):
    for fn in (rm.mount, rm.unmount, rm.delete):
        assert fn("ffffffffffff")["error_code"] == "remote_mounts.not_found"
    assert rm.update("ffffffffffff", {})["error_code"] == "remote_mounts.not_found"


def test_manual_mount_is_tried_once_on_create_but_stays_out_of_boot(box):
    # "mount at boot" off: noauto in fstab; the save itself still tries the mount
    # so a wrong address or password shows up immediately.
    r = rm.create({**NFS, "auto": False})
    assert r["success"] and r["mounted"] is True and "noauto" in box.fstab.read_text()


# --------------------------------------------------------------------------
# update
# --------------------------------------------------------------------------


def test_update_keeps_the_password_unless_told_otherwise(box):
    mount_id = rm.create(SMB)["id"]
    assert rm.update(mount_id, {"name": "Renamed"})["success"]
    assert rm._read_creds_password(mount_id) == "s3cret pass" and rm.get_mount(mount_id)["name"] == "Renamed"
    assert rm.update(mount_id, {"password": "new password"})["success"]
    assert rm._read_creds_password(mount_id) == "new password"
    assert rm.update(mount_id, {"clear_password": True})["success"]
    assert rm._read_creds_password(mount_id) == ""
    assert rm.list_mounts()["mounts"][0]["password_set"] is False


def test_update_to_guest_removes_the_credentials_file(box):
    mount_id = rm.create(SMB)["id"]
    assert rm.update(mount_id, {"smb_user": ""})["success"]
    assert not os.path.exists(rm._creds_path(mount_id))
    assert "guest" in box.fstab.read_text()


def test_update_remounts_and_changes_fstab(box):
    mount_id = rm.create(NFS)["id"]
    box.calls.clear()
    r = rm.update(mount_id, {"remote_path": "/export/other", "mountpoint": "/mnt/other"})
    assert r["success"] and r["mounted"] is True
    assert "h:/e" not in box.fstab.read_text() and "192.168.0.7:/export/other /mnt/other" in box.fstab.read_text()
    assert box.points() == ["/mnt/other"]


def test_update_refused_while_busy_changes_nothing(box):
    mount_id = rm.create(NFS)["id"]
    before = box.fstab.read_text()
    box.umount_fails = True
    r = rm.update(mount_id, {"remote_path": "/export/other"})
    assert r["error_code"] == "remote_mounts.unmount_failed"
    assert box.fstab.read_text() == before and rm.get_mount(mount_id)["remote_path"] == "/export/data"


def test_update_cannot_take_another_mounts_name_or_point(box):
    a = rm.create(NFS)["id"]
    rm.create(SMB)
    assert rm.update(a, {"name": "Backup NAS"})["error_code"] == "remote_mounts.name_taken"
    assert rm.update(a, {"mountpoint": "/mnt/backup"})["error_code"] == "remote_mounts.mountpoint_taken"
    assert rm.update(a, {"name": "Export"})["success"]  # its own name is fine


# --------------------------------------------------------------------------
# delete, listing, alert condition
# --------------------------------------------------------------------------


def test_delete_cleans_everything(box):
    mount_id = rm.create(SMB)["id"]
    assert rm.delete(mount_id)["success"]
    assert rm._load() == [] and not os.path.exists(rm._creds_path(mount_id)) and box.points() == []
    assert rm.BLOCK_BEGIN not in box.fstab.read_text()


def test_delete_refused_while_busy(box):
    mount_id = rm.create(NFS)["id"]
    box.umount_fails = True
    assert rm.delete(mount_id)["error_code"] == "remote_mounts.unmount_failed"
    assert len(rm._load()) == 1


def test_listing_has_status_usage_and_no_secrets(box):
    rm.create(SMB)
    box.mount_fails = True
    rm.create(NFS)
    rows = {m["name"]: m for m in rm.list_mounts()["mounts"]}
    up, down = rows["Backup NAS"], rows["Export"]
    assert up["mounted"] is True and up["usage"] == {"total_bytes": 1024000, "used_bytes": 256000, "available_bytes": 768000}
    assert down["mounted"] is False and down["usage"] is None
    assert up["password_set"] is True and "s3cret" not in str(rm.list_mounts())


def test_mountinfo_escapes_are_decoded(box):
    box.set_points(["/mnt/with space"])
    assert "/mnt/with space" in rm.mounted_points()


def test_down_mounts_only_lists_auto_mounts_that_are_missing(box):
    box.mount_fails = True
    rm.create(NFS)
    rm.create({**SMB, "auto": False})
    assert [m["name"] for m in rm.down_mounts()] == ["Export"]
    box.mount_fails = False
    rm.mount(rm.down_mounts()[0]["id"])
    assert rm.down_mounts() == []


def test_alert_check_reports_a_down_mount(box):
    from nas_monitor import alerts
    box.mount_fails = True
    rm.create(NFS)
    conds = alerts._check_remote_mounts({}, {}, 0)
    assert len(conds) == 1 and conds[0]["key"] == "remote_mount_down:Export" and conds[0]["severity"] == "warning"
    assert conds[0]["params"] == {"host": "192.168.0.7"}
    assert alerts.CHECK_RULE["remote_mounts"] == "services"


def test_too_many(box, monkeypatch):
    monkeypatch.setattr(rm, "MAX_MOUNTS", 1)
    rm.create(NFS)
    assert rm.create(SMB)["error_code"] == "remote_mounts.too_many"


# --------------------------------------------------------------------------
# routes
# --------------------------------------------------------------------------


@pytest.fixture
def client(box):
    from nas_monitor import app as app_module
    return app_module.app.test_client()


def test_routes_full_cycle_and_no_secret_in_the_log(client, box):
    from nas_monitor import oplog
    r = client.post("/api/remote-mounts", json=SMB)
    assert r.status_code == 200 and r.get_json()["mounted"] is True
    mount_id = r.get_json()["id"]
    listing = client.get("/api/remote-mounts").get_json()["mounts"]
    assert len(listing) == 1 and listing[0]["password_set"] is True and "s3cret" not in client.get("/api/remote-mounts").get_data(as_text=True)
    assert client.post(f"/api/remote-mounts/{mount_id}/unmount").status_code == 200
    assert client.post(f"/api/remote-mounts/{mount_id}/mount").status_code == 200
    assert client.put(f"/api/remote-mounts/{mount_id}", json={"name": "Other"}).status_code == 200
    assert client.delete(f"/api/remote-mounts/{mount_id}").status_code == 200
    assert client.get("/api/remote-mounts").get_json()["mounts"] == []
    events = oplog.list_events()
    assert {e["action"] for e in events if e["category"] == "remote_mounts"} >= {"create", "mount", "unmount", "update", "delete"}
    assert "s3cret" not in str(events)


def test_route_errors(client, box):
    bad = client.post("/api/remote-mounts", json={**SMB, "host": "bad host"})
    assert bad.status_code == 400 and bad.get_json()["error_code"] == "remote_mounts.invalid_value"
    assert client.delete("/api/remote-mounts/ffffffffffff").status_code == 400


def test_route_refuses_unmount_and_delete_while_a_share_lives_there(client, box, monkeypatch):
    from nas_monitor import app as app_module
    mount_id = client.post("/api/remote-mounts", json=NFS).get_json()["id"]
    monkeypatch.setattr(app_module.smb_shares, "list_shares", lambda: {"shares": [{"name": "media", "path": "/mnt/export/media"}]})
    for r in (client.post(f"/api/remote-mounts/{mount_id}/unmount"), client.delete(f"/api/remote-mounts/{mount_id}"),
              client.put(f"/api/remote-mounts/{mount_id}", json={"remote_path": "/x"})):
        assert r.status_code == 400 and r.get_json()["error_code"] == "remote_mounts.blocked_by_shares"
        assert r.get_json()["error_context"]["shares"] == "media"
    assert len(rm._load()) == 1 and rm.is_mounted(rm.get_mount(mount_id))


# --------------------------------------------------------------------------
# mount point preparation (the real function) and backup interplay
# --------------------------------------------------------------------------


def test_prepare_mountpoint_real_function(tmp_path, monkeypatch):
    monkeypatch.setattr(rm, "MOUNTINFO_PATH", str(tmp_path / "none"))
    fresh = tmp_path / "new" / "dir"
    assert rm._prepare_mountpoint(str(fresh)) is None and fresh.is_dir()
    assert rm._prepare_mountpoint(str(fresh)) is None  # empty directory is fine
    (fresh / "file").write_text("x")
    assert rm._prepare_mountpoint(str(fresh))["error_code"] == "remote_mounts.mountpoint_not_empty"
    plain = tmp_path / "plainfile"
    plain.write_text("x")
    assert rm._prepare_mountpoint(str(plain))["error_code"] == "remote_mounts.mountpoint_not_empty"
    link = tmp_path / "link"
    os.symlink(str(fresh), str(link))
    assert rm._prepare_mountpoint(str(link))["error_code"] == "remote_mounts.mountpoint_not_empty"


def test_backup_restore_does_not_copy_the_managed_block_line_by_line(box, tmp_path, monkeypatch):
    from nas_monitor import config_backup, disk_mutate
    monkeypatch.setattr(disk_mutate, "MOUNT_BASE", "/srv")
    monkeypatch.setattr(config_backup, "FSTAB", str(box.fstab))
    rm.create({**NFS, "mountpoint": "/srv/nfsremote"})
    backup_text = box.fstab.read_bytes()
    box.fstab.write_text("UUID=abc / ext4 defaults 0 1\n")  # fresh system without the block
    steps = []
    config_backup._restore_fstab(backup_text, False, steps.append, print)
    assert not any("nfsremote" in s for s in steps)
    assert any("/srv/data" in s for s in steps)  # ordinary /srv mounts are still offered


# --------------------------------------------------------------------------
# browsing shares / exports (discover)
# --------------------------------------------------------------------------

SMB_LISTING = "Disk|media|Filmy i muzyka\nDisk|Backup|\nDisk|hidden$|admin\nIPC|IPC$|IPC Service\nPrinter|lp|drukarka\n"


@pytest.fixture
def net(monkeypatch, tmp_path):
    from nas_monitor import state_store
    monkeypatch.setattr(state_store, "STATE_DIR", str(tmp_path))
    calls = []
    reply = {"value": (0, "", "")}

    def run(cmd, timeout=8, input_text=None, extra_env=None):
        calls.append({"cmd": cmd, "env": extra_env})
        return reply["value"]
    monkeypatch.setattr(rm.system_tools, "run", run)
    monkeypatch.setattr(rm.system_tools, "find_binary", lambda n: "/usr/bin/" + n)
    return calls, reply


def test_discover_smb_lists_only_real_disk_shares(net):
    calls, reply = net
    reply["value"] = (0, SMB_LISTING, "")
    res = rm.discover({"protocol": "smb", "host": "storage1", "smb_user": "jan", "password": "sekret"})
    assert res["success"] and [s["name"] for s in res["shares"]] == ["Backup", "media"]
    assert res["shares"][1]["comment"] == "Filmy i muzyka"
    cmd = calls[0]["cmd"]
    assert cmd[:3] == ["/usr/bin/smbclient", "-L", "//storage1"] and "-g" in cmd and "jan" in cmd
    assert "sekret" not in " ".join(cmd) and calls[0]["env"] == {"PASSWD": "sekret"}


def test_discover_smb_guest_domain_and_version(net):
    calls, reply = net
    reply["value"] = (0, SMB_LISTING, "")
    rm.discover({"protocol": "smb", "host": "storage1"})
    assert "-N" in calls[0]["cmd"] and calls[0]["env"] is None and "-U" not in calls[0]["cmd"]
    rm.discover({"protocol": "smb", "host": "storage1", "smb_user": "jan", "smb_domain": "WORK", "smb_version": "2.1", "password": "x"})
    cmd = calls[1]["cmd"]
    assert cmd[cmd.index("-U") + 1] == "WORK\\jan" and cmd[cmd.index("-m") + 1] == "SMB2"


def test_discover_uses_stored_password_when_field_is_empty(net, tmp_path):
    calls, reply = net
    reply["value"] = (0, SMB_LISTING, "")
    rm._write_creds("aabbccddeeff", "jan", "stored-pass", "")
    rm.discover({"protocol": "smb", "host": "storage1", "smb_user": "jan", "mount_id": "aabbccddeeff"})
    assert calls[0]["env"] == {"PASSWD": "stored-pass"}
    rm.discover({"protocol": "smb", "host": "storage1", "smb_user": "jan", "mount_id": "aabbccddeeff", "password": "typed"})
    assert calls[1]["env"] == {"PASSWD": "typed"}


@pytest.mark.parametrize("err,code", [
    ("session setup failed: NT_STATUS_LOGON_FAILURE", "remote_mounts.discover_auth_failed"),
    ("Connection to storage1 failed (Error NT_STATUS_HOST_UNREACHABLE)", "remote_mounts.discover_unreachable"),
    ("Connection to storage1 failed (Error NT_STATUS_CONNECTION_REFUSED)", "remote_mounts.discover_unreachable"),
    ("something odd happened", "remote_mounts.discover_failed"),
])
def test_discover_smb_errors(net, err, code):
    _, reply = net
    reply["value"] = (1, "", err)
    res = rm.discover({"protocol": "smb", "host": "storage1", "smb_user": "jan", "password": "x"})
    assert not res["success"] and res["error_code"] == code


def test_discover_timeout_is_unreachable(net):
    _, reply = net
    reply["value"] = (124, "", "smbclient: timed out after 20s")
    assert rm.discover({"protocol": "smb", "host": "storage1"})["error_code"] == "remote_mounts.discover_unreachable"


def test_discover_nfs_exports(net):
    calls, reply = net
    reply["value"] = (0, "/srv/media  192.168.0.0/24\n/srv/backup *\n\n", "")
    res = rm.discover({"protocol": "nfs", "host": "storage1"})
    assert res["success"] and res["shares"] == [{"name": "/srv/backup", "comment": "*"}, {"name": "/srv/media", "comment": "192.168.0.0/24"}]
    assert calls[0]["cmd"] == ["/usr/bin/showmount", "-e", "--no-headers", "storage1"]
    reply["value"] = (1, "", "clnt_create: RPC: Program not registered")
    assert rm.discover({"protocol": "nfs", "host": "storage1"})["error_code"] == "remote_mounts.discover_failed"


def test_discover_validation_and_missing_tools(net, monkeypatch):
    assert rm.discover({"protocol": "sshfs", "host": "h"})["error_code"] == "remote_mounts.invalid_value"
    assert rm.discover({"protocol": "smb", "host": "bad host; rm"})["error_code"] == "remote_mounts.invalid_value"
    assert rm.discover({"protocol": "smb", "host": "-oProxy"})["error_code"] == "remote_mounts.invalid_value"
    assert rm.discover({"protocol": "smb", "host": "h", "smb_version": "9"})["error_code"] == "remote_mounts.invalid_value"
    assert rm.discover({"protocol": "smb", "host": "h", "smb_user": "a", "password": "x\ny"})["error_code"] == "remote_mounts.invalid_value"
    monkeypatch.setattr(rm.system_tools, "find_binary", lambda n: None)
    assert rm.discover({"protocol": "smb", "host": "h"})["error_code"] == "system.tool_missing"
    assert rm.discover({"protocol": "nfs", "host": "h"})["error_code"] == "system.tool_missing"


def test_discover_endpoint_never_logs_and_hides_password(net, monkeypatch):
    from nas_monitor import app as A
    _, reply = net
    reply["value"] = (0, SMB_LISTING, "")
    logged = []
    monkeypatch.setattr(A.oplog, "log_event", lambda *a, **k: logged.append((a, k)))
    client = A.app.test_client()
    res = client.post("/api/remote-mounts/discover", json={"protocol": "smb", "host": "storage1", "smb_user": "jan", "password": "sekret"})
    assert res.status_code == 200 and "sekret" not in res.get_data(as_text=True) and not logged
    reply["value"] = (1, "", "NT_STATUS_LOGON_FAILURE")
    res = client.post("/api/remote-mounts/discover", json={"protocol": "smb", "host": "storage1", "smb_user": "jan", "password": "sekret"})
    assert res.status_code == 400 and res.get_json()["error_code"] == "remote_mounts.discover_auth_failed"
