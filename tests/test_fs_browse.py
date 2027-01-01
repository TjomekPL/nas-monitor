import os

import pytest

from nas_monitor import fs_browse, remote_mounts, state_store


@pytest.fixture
def tree(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, "STATE_DIR", str(tmp_path / "state"))
    os.makedirs(state_store.STATE_DIR)
    monkeypatch.setattr(remote_mounts, "MOUNTINFO_PATH", str(tmp_path / "mi"))
    (tmp_path / "mi").write_text("")
    root = tmp_path / "data"
    for d in ("Beta", "alfa", ".hidden", "gamma/deep"):
        (root / d).mkdir(parents=True)
    (root / "file.txt").write_text("x")
    return root


def test_lists_only_visible_directories_sorted(tree):
    res = fs_browse.browse(str(tree))
    assert res["success"] and [d["name"] for d in res["dirs"]] == ["alfa", "Beta", "gamma"]
    assert res["parent"] == str(tree.parent) and res["dirs"][0]["path"] == str(tree / "alfa")
    assert "file.txt" not in str(res)


def test_normalizes_and_handles_parent(tree):
    res = fs_browse.browse(str(tree / "gamma" / ".." / "alfa"))
    assert res["path"] == str(tree / "alfa") and res["dirs"] == []
    root = fs_browse.browse("/")
    assert root["success"] and root["parent"] is None and not {"proc", "sys", "dev"} & {d["name"] for d in root["dirs"]}
    assert fs_browse.browse("")["path"] == "/"


@pytest.mark.parametrize("bad,code", [("relative/path", "fs.invalid_path"), ("/a\x00b", "fs.invalid_path")])
def test_invalid_paths(bad, code):
    assert fs_browse.browse(bad)["error_code"] == code


def test_missing_and_not_a_directory(tree):
    assert fs_browse.browse(str(tree / "nope"))["error_code"] == "fs.not_found"
    assert fs_browse.browse(str(tree / "file.txt"))["error_code"] == "fs.not_directory"


def test_entry_cap(tree, monkeypatch):
    monkeypatch.setattr(fs_browse, "MAX_ENTRIES", 2)
    res = fs_browse.browse(str(tree))
    assert len(res["dirs"]) == 2 and res["truncated"] is True


def test_flags_an_unmounted_remote_mount(tree, monkeypatch):
    mp = str(tree / "alfa")
    state_store.save(remote_mounts.CONFIG_FILE, {"mounts": [{
        "id": "aabbccddeeff", "name": "kopie", "protocol": "nfs", "host": "h", "remote_path": "/x", "mountpoint": mp,
        "read_only": False, "auto": False}]})
    assert fs_browse.browse(mp)["remote"] == {"name": "kopie", "mountpoint": mp, "mounted": False}
    assert fs_browse.browse(str(tree))["remote"] is None
    assert fs_browse.browse(str(tree / "gamma"))["remote"] is None


def test_endpoint(tree):
    from nas_monitor import app as A
    c = A.app.test_client()
    res = c.get("/api/fs/browse", query_string={"path": str(tree)})
    assert res.status_code == 200 and res.get_json()["dirs"][0]["name"] == "alfa"
    bad = c.get("/api/fs/browse", query_string={"path": "/nonexistent-dir-xyz"})
    assert bad.status_code == 400 and bad.get_json()["error_code"] == "fs.not_found"
