import os

ROOT = os.path.join(os.path.dirname(__file__), "..", "nas_monitor")


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
        return fh.read()


def test_dashboard_loads_the_password_manager_blocker_before_the_app():
    html = _read("templates", "dashboard.html")
    assert "no-autofill.js" in html
    assert html.index("no-autofill.js") < html.index("dashboard.js'")


def test_login_page_keeps_the_password_manager_working():
    assert "no-autofill.js" not in _read("templates", "login.html")


def test_blocker_covers_the_common_password_managers_and_late_fields():
    js = _read("static", "no-autofill.js")
    for attr in ("data-bwignore", "data-lpignore", "data-1p-ignore"):
        assert attr in js
    assert "MutationObserver" in js
