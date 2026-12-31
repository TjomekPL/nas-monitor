from __future__ import annotations

import json
import os
import socketserver
import tempfile
import threading

import pytest

from nas_monitor import app as app_module
from nas_monitor import docker_manage

ID_A = "a" * 64
ID_B = "b" * 64

CONTAINERS = [
    {"Id": ID_B, "Names": ["/web"], "Image": "nginx:latest", "State": "running", "Status": "Up 3 hours",
     "Created": 1700000000, "Labels": {"com.docker.compose.project": "stack"}, "HostConfig": {"NetworkMode": "bridge"},
     "Ports": [{"IP": "0.0.0.0", "PrivatePort": 80, "PublicPort": 8080, "Type": "tcp"},
               {"IP": "::", "PrivatePort": 80, "PublicPort": 8080, "Type": "tcp"},
               {"PrivatePort": 443, "Type": "tcp"}]},
    {"Id": ID_A, "Names": ["/domoticz"], "Image": "domoticz/domoticz", "State": "exited", "Status": "Exited (0) 2 days ago",
     "Created": 1700000001, "Labels": {}, "HostConfig": {"NetworkMode": "host"}, "Ports": []},
]


def frame(kind: int, text: str) -> bytes:
    data = text.encode()
    return bytes([kind, 0, 0, 0]) + len(data).to_bytes(4, "big") + data


class FakeDocker:
    """A tiny Engine-API stand-in on a real unix socket."""

    def __init__(self):
        self.calls = []
        self.logs_body = frame(1, "hello\n") + frame(2, "oops\n")
        self.action_status = 204
        self.action_body = b""
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "docker.sock")
        fake = self

        class H(socketserver.StreamRequestHandler):
            def handle(self):
                line = self.rfile.readline().decode()
                method, target, _ = line.split(" ", 2)
                while self.rfile.readline().strip():
                    pass
                fake.calls.append((method, target))
                status, body = 200, b""
                if target == "/_ping":
                    body = b"OK"
                elif target.startswith("/containers/json"):
                    body = json.dumps(CONTAINERS).encode()
                elif "/logs" in target:
                    body = fake.logs_body
                elif method == "POST":
                    status, body = fake.action_status, fake.action_body
                self.wfile.write(f"HTTP/1.1 {status} X\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)

        self.server = socketserver.ThreadingUnixStreamServer(self.path, H)
        threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.01), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def docker(monkeypatch):
    fake = FakeDocker()
    monkeypatch.setattr(docker_manage, "SOCKET_PATH", fake.path)
    yield fake
    fake.close()


def test_unavailable_when_socket_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(docker_manage, "SOCKET_PATH", str(tmp_path / "none.sock"))
    assert docker_manage.list_containers() == {"available": False, "containers": []}
    assert docker_manage.is_available() is False


def test_list_containers_shapes_and_dedupes_ports(docker):
    data = docker_manage.list_containers()
    assert data["available"] is True
    web = next(c for c in data["containers"] if c["name"] == "web")
    assert web["id"] == ID_B[:12] and web["state"] == "running" and web["project"] == "stack"
    assert web["ports"] == [{"public": 8080, "private": 80, "type": "tcp"}]  # IPv4+IPv6 once, unpublished 443 dropped
    dom = next(c for c in data["containers"] if c["name"] == "domoticz")
    assert dom["host_network"] is True and dom["ports"] == []
    assert [c["name"] for c in data["containers"]] == ["domoticz", "web"]  # no project first, then by project


@pytest.mark.parametrize("action", ["start", "stop", "restart", "pause", "unpause"])
def test_actions_hit_the_right_endpoint(docker, action):
    assert docker_manage.container_action(ID_A[:12], action) == {"success": True}
    assert docker.calls[-1] == ("POST", f"/containers/{ID_A[:12]}/{action}")


def test_already_in_state_counts_as_success(docker):
    docker.action_status = 304
    assert docker_manage.container_action(ID_A, "start")["success"] is True


def test_action_errors(docker):
    docker.action_status = 404
    assert docker_manage.container_action(ID_A, "stop")["error_code"] == "docker.not_found"
    docker.action_status = 500
    docker.action_body = json.dumps({"message": "driver failed"}).encode()
    r = docker_manage.container_action(ID_A, "stop")
    assert r["error_code"] == "docker.action_failed" and "driver failed" in r["error_context"]["detail"]


@pytest.mark.parametrize("bad", ["", "../etc", "web", "ABC123456789", "a" * 11, "a" * 65, "a1/stop", "a b"])
def test_ids_are_validated_before_touching_the_socket(docker, bad):
    assert docker_manage.container_action(bad, "stop")["error_code"] == "docker.invalid_id"
    assert docker_manage.container_logs(bad)["error_code"] == "docker.invalid_id"
    assert docker.calls == []


def test_unknown_action_rejected(docker):
    assert docker_manage.container_action(ID_A, "rm")["error_code"] == "docker.invalid_action"
    assert docker.calls == []


def test_action_when_docker_down(monkeypatch, tmp_path):
    monkeypatch.setattr(docker_manage, "SOCKET_PATH", str(tmp_path / "none.sock"))
    assert docker_manage.container_action(ID_A, "stop")["error_code"] == "docker.unavailable"


def test_logs_demuxed(docker):
    r = docker_manage.container_logs(ID_A, 50)
    assert r["success"] is True and r["logs"] == "hello\noops\n"
    assert docker.calls[-1][1].endswith("tail=50")


def test_logs_tty_container_is_plain_text(docker):
    docker.logs_body = b"plain tty output\nsecond line\n"
    assert docker_manage.container_logs(ID_A)["logs"] == "plain tty output\nsecond line\n"


def test_logs_tail_is_clamped(docker):
    docker_manage.container_logs(ID_A, 10**9)
    assert docker.calls[-1][1].endswith(f"tail={docker_manage.LOG_TAIL_MAX}")
    docker_manage.container_logs(ID_A, "junk")
    assert docker.calls[-1][1].endswith(f"tail={docker_manage.LOG_TAIL_DEFAULT}")
    docker_manage.container_logs(ID_A, -5)
    assert docker.calls[-1][1].endswith("tail=1")


def test_logs_truncated_by_text_not_by_frame(docker, monkeypatch):
    monkeypatch.setattr(docker_manage, "LOG_MAX_BYTES", 20)
    docker.logs_body = frame(1, "x" * 100 + "\n") + frame(1, "END\n")
    out = docker_manage.container_logs(ID_A)["logs"]
    assert len(out) == 20 and out.endswith("END\n") and "\x00" not in out


# ---- API ----------------------------------------------------------------

@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


def test_api_list(client, docker):
    data = client.get("/api/docker/containers").get_json()
    assert data["available"] is True and len(data["containers"]) == 2


def test_api_action_and_log_entry(client, docker):
    r = client.post(f"/api/docker/containers/{ID_A[:12]}/restart")
    assert r.status_code == 200 and r.get_json() == {"success": True}


def test_api_action_errors(client, docker):
    assert client.post("/api/docker/containers/nothex/stop").status_code == 400
    assert client.post(f"/api/docker/containers/{ID_A}/explode").status_code == 400
    docker.action_status = 404
    assert client.post(f"/api/docker/containers/{ID_A}/stop").status_code == 404


def test_api_logs(client, docker):
    r = client.get(f"/api/docker/containers/{ID_A}/logs?tail=10")
    assert r.status_code == 200 and "hello" in r.get_json()["logs"]
    assert client.get("/api/docker/containers/zzz/logs").status_code == 400


def test_api_when_docker_missing(client, monkeypatch, tmp_path):
    monkeypatch.setattr(docker_manage, "SOCKET_PATH", str(tmp_path / "none.sock"))
    assert client.get("/api/docker/containers").get_json() == {"available": False, "containers": []}
