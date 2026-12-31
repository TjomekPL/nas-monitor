"""Guards the systemd unit: the hardening block must stay, and the options
that would break real features (see the comment in nas-monitor.service)
must never sneak in."""
import os

UNIT = os.path.join(os.path.dirname(__file__), "..", "nas-monitor.service")


def _directives():
    out = {}
    for line in open(UNIT, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


def test_hardening_present():
    d = _directives()
    for key in ("NoNewPrivileges", "LockPersonality", "RestrictSUIDSGID", "RestrictRealtime"):
        assert d.get(key) == "true", key


def test_options_that_break_features_are_absent():
    d = _directives()
    for key in ("ProtectSystem", "ProtectKernelTunables", "ProtectKernelModules", "PrivateTmp",
                "ProtectControlGroups", "ProtectHome", "MemoryDenyWriteExecute", "ReadOnlyPaths"):
        assert key not in d, key
    assert "CAP_SYS_ADMIN" not in d.get("CapabilityBoundingSet", "")
    assert "CAP_SYS_MODULE" not in d.get("CapabilityBoundingSet", "")


def test_bind_placeholder_kept_for_install_sh():
    assert "__BIND_ADDR__" in open(UNIT, encoding="utf-8").read()


def test_setuid_setgid_are_ambient_so_apt_can_drop_privileges():
    d = _directives()
    ambient = d.get("AmbientCapabilities", "")
    assert "CAP_SETUID" in ambient and "CAP_SETGID" in ambient
    bounding = d.get("CapabilityBoundingSet", "")
    assert "CAP_SETUID" not in bounding and "CAP_SETGID" not in bounding
