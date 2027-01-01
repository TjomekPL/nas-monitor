"""The "shut the remote server down" wizard: key, install, sudo, test - all with a fake ssh."""

import pytest

from nas_monitor import remote_mounts, shutdown_setup, ssh_keys, state_store, system_tools

PUB = "ssh-ed25519 AAAAC3Nza nas-sync@nas-monitor"
SECRET = "S3cret-Pass-123"


class FakeSsh:
    """Answers the wizard's ssh / sshpass calls. sudo_ok flips once the sudoers script ran."""

    def __init__(self, monkeypatch, key=True, password_ok=True, key_login_after_deploy=True, sudo_ok=True, has_sudo_rule=False):
        self.calls: list[dict] = []
        self.key = key
        self.password_ok = password_ok
        self.key_login = False
        self.key_login_after_deploy = key_login_after_deploy
        self.sudo_ok = sudo_ok
        self.rule = has_sudo_rule
        self.generated = 0
        monkeypatch.setattr(system_tools, "find_binary", lambda n: f"/usr/bin/{n}")
        monkeypatch.setattr(system_tools, "run", self.run)
        monkeypatch.setattr(ssh_keys, "ensure_sync_account_exists", lambda: {"success": True})
        monkeypatch.setattr(ssh_keys, "get_key_status", lambda u: {"has_key": self.key, "public_key": PUB if self.key else None})
        monkeypatch.setattr(ssh_keys, "generate_key", self.generate)
        monkeypatch.setattr(remote_mounts, "_ssh_key_path", lambda u: "/keys/id_ed25519" if self.key else None)

    def generate(self, user):
        self.generated += 1
        self.key = True
        return {"success": True, "public_key": PUB}

    def run(self, cmd, timeout=0, input_text=None, extra_env=None):
        self.calls.append({"cmd": cmd, "input": input_text, "env": extra_env or {}})
        script = cmd[-1]
        if cmd[0].endswith("sshpass"):
            if not self.password_ok:
                return 5, "", "Permission denied, please try again."
            if "authorized_keys" in script:
                self.key_login = self.key_login_after_deploy
                return 0, "", ""
            if "sudoers.d" in script:
                self.rule = self.sudo_ok
                return (0, "", "") if self.sudo_ok else (1, "", "sudo: 1 incorrect password attempt")
            return 0, "", ""
        if script == "true":
            return (0, "", "") if self.key_login else (255, "", "Permission denied (publickey).")
        if script.startswith("sudo -n -l"):
            return (0, "", "") if self.rule else (1, "", "sudo: a password is required")
        return 0, "", ""


def step(result, step_id):
    return next(s for s in result["steps"] if s["id"] == step_id)


def run(**kw):
    args = {"host": "storage1", "port": 22, "user": "root", "system": "omv", "command": "systemctl poweroff", "password": SECRET}
    args.update(kw)
    return shutdown_setup.setup(**args)


def test_root_happy_path_and_the_password_stays_out_of_argv(monkeypatch):
    fake = FakeSsh(monkeypatch)
    r = run()
    assert r["success"] is True and r["public_key"] == PUB and r["manual"] is False
    assert [s["id"] for s in r["steps"]] == ["key", "deploy", "login", "permission"]
    assert all(s["ok"] for s in r["steps"])
    deploy = next(c for c in fake.calls if c["cmd"][0].endswith("sshpass"))
    assert deploy["input"] == PUB + "\n" and deploy["env"] == {"SSHPASS": SECRET}
    assert "-e" in deploy["cmd"] and "PubkeyAuthentication=no" in deploy["cmd"]
    assert not any(SECRET in " ".join(c["cmd"]) for c in fake.calls)
    assert SECRET not in str(r)


def test_generates_a_key_when_the_account_has_none(monkeypatch):
    fake = FakeSsh(monkeypatch, key=False)
    r = run()
    assert fake.generated == 1 and step(r, "key")["detail"] == "created" and r["success"] is True


def test_without_a_password_only_tests(monkeypatch):
    FakeSsh(monkeypatch, key_login_after_deploy=False)
    r = run(password="")
    assert step(r, "deploy")["ok"] is None
    assert step(r, "login")["ok"] is False and r["success"] is False and r["manual"] is True
    assert r["public_key"] == PUB          # the UI shows it for manual installation


def test_already_installed_key_needs_no_password(monkeypatch):
    fake = FakeSsh(monkeypatch)
    fake.key_login = True
    r = run(password="")
    assert r["success"] is True and step(r, "deploy")["ok"] is None


def test_wrong_password(monkeypatch):
    FakeSsh(monkeypatch, password_ok=False, key_login_after_deploy=False)
    r = run()
    assert step(r, "deploy")["ok"] is False and "Permission denied" in step(r, "deploy")["detail"]
    assert r["success"] is False and r["manual"] is True


def test_non_root_gets_a_narrow_sudo_rule(monkeypatch):
    fake = FakeSsh(monkeypatch)
    r = run(user="backup")
    assert r["success"] is True
    assert [s["id"] for s in r["steps"]] == ["key", "deploy", "login", "sudo", "permission"]
    assert r["remote_command"] == "sudo -n systemctl poweroff"
    sudo = next(c for c in fake.calls if "sudoers.d" in c["cmd"][-1])
    assert sudo["input"] == SECRET + "\n" and sudo["env"] == {"SSHPASS": SECRET}
    script = sudo["cmd"][-1]
    assert script.startswith("sudo -S -p ''") and "visudo -cf" in script and "NOPASSWD" in script
    assert "backup" in script and "systemctl" in script and "poweroff" in script
    assert "ALL=(root) NOPASSWD: %s poweroff" in script          # only that one command
    assert "ALL=(ALL)" not in script and "NOPASSWD: ALL" not in script
    assert not any(SECRET in " ".join(c["cmd"]) for c in fake.calls)


def test_sudo_rule_is_skipped_when_it_is_already_there(monkeypatch):
    fake = FakeSsh(monkeypatch, has_sudo_rule=True)
    r = run(user="backup")
    assert r["success"] is True and all(s["id"] != "sudo" for s in r["steps"])
    assert not any("sudoers.d" in c["cmd"][-1] for c in fake.calls)


def test_sudo_rule_can_be_switched_off(monkeypatch):
    fake = FakeSsh(monkeypatch)
    r = run(user="backup", install_sudo=False)
    assert r["success"] is False and r["manual"] is True and step(r, "permission")["ok"] is False
    assert not any("sudoers.d" in c["cmd"][-1] for c in fake.calls)


def test_sudo_failure_is_reported(monkeypatch):
    FakeSsh(monkeypatch, sudo_ok=False)
    r = run(user="backup")
    assert step(r, "sudo")["ok"] is False and r["success"] is False and r["manual"] is True


@pytest.mark.parametrize("system,user,command", [("truenas_scale", "admin", "systemctl poweroff"), ("truenas_core", "root", "shutdown -p now")])
def test_truenas_is_tested_but_its_sudo_is_never_edited(monkeypatch, system, user, command):
    fake = FakeSsh(monkeypatch)
    r = run(system=system, user="admin", command=command)
    assert r["success"] is False and r["manual"] is True          # sudo is owned by the GUI there
    assert not any("sudoers.d" in c["cmd"][-1] for c in fake.calls)
    assert shutdown_setup.SYSTEMS[system]["user"] == user and shutdown_setup.SYSTEMS[system]["command"] == command


def test_custom_command_reaches_the_sudo_check(monkeypatch):
    fake = FakeSsh(monkeypatch, has_sudo_rule=True)
    r = run(user="backup", system="linux", command="shutdown -h now")
    assert r["success"] is True
    assert any(c["cmd"][-1] == "sudo -n -l shutdown -h now" for c in fake.calls)


@pytest.mark.parametrize("patch,field", [
    ({"system": "windows"}, "system"), ({"host": "a b"}, "host"), ({"host": ""}, "host"), ({"user": "Ro ot"}, "user"),
    ({"user": "a;b"}, "user"), ({"port": 0}, "port"), ({"port": 70000}, "port"), ({"port": "22"}, "port"),
    ({"command": "poweroff; rm -rf /"}, "command"), ({"command": "poweroff $(id)"}, "command"), ({"command": ""}, "command"),
    ({"command": "a b c d e f g"}, "command"), ({"command": "poweroff | tee x"}, "command"),
])
def test_invalid_input_is_rejected_before_any_ssh(monkeypatch, patch, field):
    fake = FakeSsh(monkeypatch)
    r = run(**patch)
    assert r["success"] is False and r["error_code"] == "remote_setup.invalid_value" and r["error_context"]["field"] == field
    assert fake.calls == []


def test_only_the_sync_account_may_be_used(monkeypatch):
    fake = FakeSsh(monkeypatch)
    r = run(key_user="root")
    assert r["error_code"] == "ssh_keys.not_sync_account" and fake.calls == []


# ---- the HTTP route ----


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(state_store, "STATE_DIR", str(tmp_path))
    from nas_monitor import app as A
    return A.app.test_client()


def test_route_returns_steps_and_never_logs_the_password(client, monkeypatch):
    from nas_monitor import oplog
    FakeSsh(monkeypatch)
    res = client.post("/api/remote-power/setup", json={"host": "storage1", "port": 22, "user": "root", "system": "omv",
                                                       "command": "systemctl poweroff", "password": SECRET})
    body = res.get_json()
    assert res.status_code == 200 and body["success"] is True and body["steps"]
    assert SECRET not in res.get_data(as_text=True)
    events = oplog.list_events()
    assert events and events[-1]["category"] == "certs" and events[-1]["action"] == "shutdown_setup"
    assert SECRET not in str(events)


def test_route_validation_error(client, monkeypatch):
    FakeSsh(monkeypatch)
    res = client.post("/api/remote-power/setup", json={"host": "x y", "user": "root", "system": "omv"})
    assert res.status_code == 400 and res.get_json()["error_code"] == "remote_setup.invalid_value"
    assert client.post("/api/remote-power/setup", json={"host": "storage1", "user": "root", "system": "omv", "port": True}).status_code == 400


def test_task_stores_the_system_and_the_command(tmp_path, monkeypatch):
    from nas_monitor import scheduler
    monkeypatch.setattr(state_store, "STATE_DIR", str(tmp_path))
    raw = {"mac": "aa:bb:cc:dd:ee:ff", "shutdown": True, "ssh_user": "admin", "shutdown_system": "truenas_scale",
           "shutdown_command": "systemctl poweroff"}
    out, err = scheduler._validate_wake(raw, {})
    assert err is None and out["shutdown_system"] == "truenas_scale" and out["shutdown_command"] == "systemctl poweroff"
    out, err = scheduler._validate_wake({"mac": "aa:bb:cc:dd:ee:ff", "ssh_user": "root"}, {})
    assert out["shutdown_system"] == "linux" and out["shutdown_command"] == shutdown_setup.DEFAULT_COMMAND
    for bad in ({"shutdown_command": "poweroff; id"}, {"shutdown_system": "windows"}):
        out, err = scheduler._validate_wake({"mac": "aa:bb:cc:dd:ee:ff", "ssh_user": "root", **bad}, {})
        assert out is None and err["error_code"] == "tasks.invalid_value"


def test_ssh_shutdown_uses_the_given_command(monkeypatch):
    from nas_monitor import remote_power
    seen = []
    monkeypatch.setattr(system_tools, "find_binary", lambda n: "/usr/bin/ssh")
    monkeypatch.setattr(system_tools, "run", lambda cmd, **k: seen.append(cmd) or (0, "", ""))
    remote_power.ssh_shutdown("storage1", "root", 22, "/k", "shutdown -p now")
    remote_power.ssh_shutdown("storage1", "admin", 22, "/k", "shutdown -p now")
    assert seen[0][-1] == "shutdown -p now" and seen[1][-1] == "sudo -n shutdown -p now"
