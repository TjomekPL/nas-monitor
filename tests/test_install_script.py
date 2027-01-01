"""install.sh is incremental: heavy steps run only when their input changed.

The real script runs here against a fake filesystem root
(NAS_MONITOR_INSTALL_ROOT) with stub `apt-get`, `systemctl`, `pip`, `git`,
`dpkg-query`... that just record what they were asked to do.
"""
import os
import shutil
import stat
import subprocess

import pytest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

STUBS = {
    "apt-get": 'echo "apt-get $*" >> "$CALLS"',
    "nginx": 'echo "nginx $*" >> "$CALLS"',
    "git": 'echo "git $*" >> "$CALLS"',
    "hostname": 'echo 192.0.2.10',
    "getent": 'if [ "$1" = group ] && [ "$2" = smb_users ]; then echo "smb_users:x:1000:anna"; else exit 2; fi',
    "dpkg-query": 'pkg="${@: -1}"; if [ -n "${FAKE_MISSING_PKG:-}" ] && [ "$pkg" = "$FAKE_MISSING_PKG" ]; then exit 1; fi; printf "ii "',
    "systemctl": '''echo "systemctl $*" >> "$CALLS"
case "$1" in
  is-active)
    shift; [ "$1" = --quiet ] && shift
    grep -qx "$1" "$STATE" 2>/dev/null; exit $? ;;
  restart|start) echo "$2" >> "$STATE" ;;
esac
exit 0''',
}


@pytest.fixture()
def box(tmp_path):
    root = tmp_path / "root"
    app = root / "opt" / "nas-monitor"
    app.mkdir(parents=True)
    for item in ("install.sh", "requirements.txt", "nas-monitor.service", "nginx", "fail2ban"):
        src = os.path.join(REPO, item)
        if os.path.isdir(src):
            shutil.copytree(src, app / item)
        else:
            shutil.copy(src, app / item)
    (app / ".git").mkdir()
    (app / "venv" / "bin").mkdir(parents=True)
    pip = app / "venv" / "bin" / "pip"
    pip.write_text('#!/bin/sh\necho "pip $*" >> "$CALLS"\n')
    pip.chmod(pip.stat().st_mode | stat.S_IEXEC)
    py = app / "venv" / "bin" / "python"
    py.write_text("#!/bin/sh\nexit 0\n")
    py.chmod(py.stat().st_mode | stat.S_IEXEC)
    tls = root / "etc" / "nas-monitor" / "tls"
    tls.mkdir(parents=True)
    (tls / "nas-monitor.crt").write_text("crt")
    (tls / "nas-monitor.key").write_text("key")
    (root / "etc" / "nas-monitor" / "auth-credentials.json").write_text("{}")

    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in STUBS.items():
        f = bindir / name
        f.write_text("#!/bin/bash\n" + body + "\n")
        f.chmod(f.stat().st_mode | stat.S_IEXEC)

    class Box:
        pass

    b = Box()
    b.root, b.app = root, app
    b.calls = tmp_path / "calls.log"
    b.state = tmp_path / "active.txt"
    b.calls.write_text("")
    b.state.write_text("")
    b.bindir = bindir

    def run(*args, missing_pkg="", check=True):
        env = dict(os.environ)
        env.update({
            "PATH": f"{bindir}:{env['PATH']}",
            "NAS_MONITOR_INSTALL_ROOT": str(root),
            "CALLS": str(b.calls),
            "STATE": str(b.state),
            "FAKE_MISSING_PKG": missing_pkg,
        })
        b.calls.write_text("")
        res = subprocess.run(["bash", str(app / "install.sh"), *args], env=env,
                             capture_output=True, text=True, timeout=60)
        assert not check or res.returncode == 0, res.stderr + res.stdout
        b.out = res.stdout + res.stderr
        b.rc = res.returncode
        return b.calls.read_text().splitlines()

    b.run = run
    return b


def _has(calls, prefix):
    return any(c.startswith(prefix) for c in calls)


def test_first_run_does_everything(box):
    calls = box.run()
    assert _has(calls, "apt-get update")
    assert _has(calls, "apt-get install")
    assert _has(calls, "pip install")
    assert _has(calls, "systemctl restart nginx")
    assert _has(calls, "systemctl restart fail2ban")
    assert _has(calls, "systemctl daemon-reload")
    assert _has(calls, "systemctl restart accounts-daemon")
    assert _has(calls, "systemctl restart nas-monitor")


def test_second_run_skips_everything_heavy_but_still_restarts_the_service(box):
    box.run()
    calls = box.run()
    assert not _has(calls, "apt-get")
    assert not _has(calls, "pip")
    assert not _has(calls, "systemctl restart nginx")
    assert not _has(calls, "systemctl restart fail2ban")
    assert not _has(calls, "systemctl restart accounts-daemon")
    assert not _has(calls, "systemctl daemon-reload")
    assert _has(calls, "systemctl restart nas-monitor")
    assert "Pominięto" in box.out


def test_changed_requirements_run_pip_only(box):
    box.run()
    with open(box.app / "requirements.txt", "a") as fh:
        fh.write("\nnew-package==1.0\n")
    calls = box.run()
    assert _has(calls, "pip install")
    assert not _has(calls, "apt-get")
    assert not _has(calls, "systemctl restart nginx")


def test_changed_nginx_config_restarts_nginx_only(box):
    box.run()
    with open(box.app / "nginx" / "nas-monitor.conf", "a") as fh:
        fh.write("\n# changed\n")
    calls = box.run()
    assert _has(calls, "systemctl restart nginx")
    assert not _has(calls, "systemctl restart fail2ban")
    assert not _has(calls, "pip")
    assert not _has(calls, "apt-get")


def test_changed_fail2ban_config_restarts_fail2ban_only(box):
    box.run()
    jail = box.app / "fail2ban" / "nas-monitor.jail.conf"
    jail.write_text(jail.read_text() + "\n# changed\n")
    calls = box.run()
    assert _has(calls, "systemctl restart fail2ban")
    assert not _has(calls, "systemctl restart nginx")


def test_changed_service_unit_triggers_daemon_reload(box):
    box.run()
    unit = box.app / "nas-monitor.service"
    unit.write_text(unit.read_text() + "\n# changed\n")
    calls = box.run()
    assert _has(calls, "systemctl daemon-reload")
    assert not _has(calls, "apt-get")


def test_nginx_not_running_is_restarted_even_if_config_is_identical(box):
    box.run()
    box.state.write_text("fail2ban\n")  # nginx died in the meantime
    calls = box.run()
    assert _has(calls, "systemctl restart nginx")


def test_missing_package_forces_apt(box):
    box.run()
    calls = box.run(missing_pkg="nginx")
    assert _has(calls, "apt-get update")
    assert _has(calls, "apt-get install")


def test_missing_stamp_means_run_the_step(box):
    box.run()
    shutil.rmtree(box.root / "var" / "lib" / "nas-monitor" / "install-stamps")
    calls = box.run()
    assert _has(calls, "apt-get install")
    assert _has(calls, "pip install")


def test_missing_venv_is_rebuilt_even_with_matching_stamp(box):
    box.run()
    (box.app / "venv" / "bin" / "pip").unlink()
    # The stub python cannot rebuild a venv, so the run itself fails - what
    # matters is that the step was NOT skipped on the strength of the stamp.
    box.run(check=False)
    assert "Zależności Python bez zmian" not in box.out
    assert "Tworzenie virtualenv" in box.out


def test_full_flag_forces_every_step(box):
    box.run()
    calls = box.run("--full")
    assert _has(calls, "apt-get install")
    assert _has(calls, "pip install")
    assert _has(calls, "systemctl restart nginx")
    assert _has(calls, "systemctl restart fail2ban")
    assert _has(calls, "systemctl restart accounts-daemon")
    assert _has(calls, "systemctl daemon-reload")
    assert "Pominięto" not in box.out


def test_changed_package_list_triggers_apt(box):
    box.run()
    script = box.app / "install.sh"
    script.write_text(script.read_text().replace("quota avahi-daemon", "quota htop avahi-daemon", 1))
    calls = box.run()
    assert _has(calls, "apt-get install")
    assert "htop" in " ".join(c for c in calls if c.startswith("apt-get install"))


def test_unknown_option_is_rejected(box):
    box.run("--bogus", check=False)
    assert box.rc == 2


def test_failed_step_leaves_no_stamp(box):
    """A crashing apt must not be remembered as done."""
    (box.bindir / "apt-get").write_text('#!/bin/bash\nexit 100\n')
    env = dict(os.environ, PATH=f"{box.bindir}:{os.environ['PATH']}", NAS_MONITOR_INSTALL_ROOT=str(box.root),
               CALLS=str(box.calls), STATE=str(box.state))
    res = subprocess.run(["bash", str(box.app / "install.sh")], env=env, capture_output=True, text=True, timeout=60)
    assert res.returncode != 0
    assert not (box.root / "var" / "lib" / "nas-monitor" / "install-stamps" / "apt").exists()
