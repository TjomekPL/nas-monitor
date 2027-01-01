"""Every POST route must answer a malformed body with a clean 4xx (or a
normal result), never a 500 - the dashboard only ever sends well-formed
JSON objects, but a stale tab, a script or a typo shouldn't be able to
crash a handler (and spam the operations log with 'unexpected error')."""

import os
import sys
from unittest import mock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from nas_monitor import app as app_module  # noqa: E402

PAYLOADS = [
    [],
    "x",
    5,
    None,
    {"name": None, "devices": "sdb", "level": 5, "usernames": "a", "permissions": [], "group_grants": 5,
     "ip": 5, "prefixlen": "zz", "dns": "1.1.1.1", "username": None, "hostname": 5, "groups": "a",
     "spares": "x", "device": 5, "gateway": 5, "display_name": 5, "comment": 5, "token": None,
     "filesystem": 5, "label": 5, "order": "x"},
    {"permissions": {"a": "rw"}, "group_grants": {"g": 3}, "dns": [5, None], "devices": [5, None],
     "spares": [1], "usernames": [1], "order": [1, None], "remove_home": "x", "max_entries": "zz"},
]

# Routes whose happy path legitimately needs a live system; they're still
# exercised, with every external command failing.
ROUTES = sorted(
    r.rule for r in app_module.app.url_map.iter_rules()
    if "POST" in r.methods and r.endpoint not in ("static", "login")
)


@pytest.mark.parametrize("rule", ROUTES)
def test_malformed_bodies_never_cause_a_500(rule):
    path = rule
    for arg in ("array_name", "name", "username", "iface", "section", "device"):
        path = path.replace(f"<{arg}>", "x")
    client = app_module.app.test_client()
    for payload in PAYLOADS:
        with mock.patch("nas_monitor.system_tools.run", return_value=(1, "", "blocked")), \
             mock.patch.object(app_module.oplog, "log_event"):
            res = client.post(path, json=payload)
        assert res.status_code < 500, (path, payload, res.get_data(as_text=True)[:200])
