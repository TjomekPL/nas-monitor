"""
nas_monitor.task_runner
-------------------------
Executes one scheduled task; started by the task's systemd service:

    python -m nas_monitor.task_runner <task id>

Runs under a per-task lock (a second start while one is running is
recorded as "skipped", never run in parallel), with a time limit, and
appends its outcome to task_run_<id>.json. Exit code 0 when the task
succeeded, 1 otherwise (so `systemctl status` and journald agree with the
panel).

The rsync routine with a remote server, in order - every step is written
to the run's output so the history shows exactly where it stopped:
  1. is the server up?  (remembered: we only shut down what WE woke)
  2. not up -> Wake-on-LAN (repeated) and wait until its file-sharing /
     SSH port accepts connections; give up after boot_timeout
  3. mount its remote disk (if it is not mounted yet)
  4. safety checks, then rsync
  5. unmount what we mounted (a failed unmount is an error and stops the
     shutdown: powering off under a busy mount would leave it hanging)
  6. shut the server down over SSH - only if we woke it, and also after a
     failed sync (the alert still tells you), confirmed by watching it
     go down
"""

from __future__ import annotations

import collections
import datetime
import fcntl
import os
import re
import signal
import subprocess
import sys
import time
from typing import Any, Callable

from nas_monitor import remote_mounts, remote_power, scheduler, state_store, system_tools

LOCK_DIR = "/run"
SHUTDOWN_CONFIRM_SECONDS = 180
SETTLE_SECONDS = 5
WOL_REPEAT_SECONDS = 30
RSYNC_PERMISSIVE_FLAGS = ["-rltH", "--no-perms", "--no-owner", "--no-group", "--modify-window=2"]
RSYNC_FULL_FLAGS = ["-aH", "--numeric-ids"]


class Aborted(Exception):
    """The service was stopped (SIGTERM)."""


class StepFailed(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


_PROGRESS_RE = re.compile(r"^\s*[\d.,]+\s?[KMGTP]?B?\s+\d+%\s")
LIVE_MAX_BYTES = 2_000_000    # the live file is trimmed to its last LIVE_KEEP_BYTES past this
LIVE_KEEP_BYTES = 500_000
PROGRESS_INTERVAL = 2.0       # seconds between rsync progress lines in the live view


class Log:
    """Output of a run. Two destinations: a bounded, timestamped tail that
    goes into the history, and (once open_live() was called) a live file
    the dashboard's preview window follows while the task runs. rsync's
    progress lines go to the live file only, at most one every couple of
    seconds, so they neither flood nor push real lines out of the history."""

    def __init__(self) -> None:
        self.lines: collections.deque[str] = collections.deque(maxlen=400)
        self.live_path: str | None = None
        self._last_progress = 0.0
        self.tap: list[str] | None = None     # collects rsync's output lines (verification); only the first tap_limit are logged
        self.tap_limit = 0

    def open_live(self, path: str) -> None:
        self.live_path = path
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            os.close(fd)
        except OSError:
            self.live_path = None

    def _live(self, text: str) -> None:
        if not self.live_path:
            return
        try:
            with open(self.live_path, "a", encoding="utf-8", errors="replace") as fh:
                fh.write(text + "\n")
            if os.path.getsize(self.live_path) > LIVE_MAX_BYTES:
                with open(self.live_path, "rb") as fh:
                    fh.seek(-LIVE_KEEP_BYTES, os.SEEK_END)
                    tail = fh.read()
                with open(self.live_path, "wb") as fh:
                    fh.write(b"[...]\n" + tail.split(b"\n", 1)[-1])
        except OSError:
            self.live_path = None

    def add(self, text: str) -> None:
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        for line in str(text).splitlines() or [""]:
            self.lines.append(f"[{stamp}] {line}")
            self._live(f"[{stamp}] {line}")

    def raw(self, text: str) -> None:
        for line in str(text).splitlines():
            if _PROGRESS_RE.match(line):
                now = time.monotonic()
                if now - self._last_progress >= PROGRESS_INTERVAL:
                    self._last_progress = now
                    self._live(line.strip())
                continue
            if self.tap is not None:
                self.tap.append(line)
                if len(self.tap) > self.tap_limit:
                    continue
            self.lines.append(line)
            self._live(line)

    def tail(self) -> str:
        text = "\n".join(self.lines)
        return text[-scheduler.OUTPUT_TAIL_CHARS:]


# --------------------------------------------------------------------------
# run history
# --------------------------------------------------------------------------


def _append_run(task_id: str, record: dict[str, Any]) -> None:
    runs = scheduler.load_runs(task_id)
    if runs and runs[-1].get("status") == "running":
        runs.pop()  # replace our own "running" marker (or a stale one from a crash)
    runs.append(record)
    state_store.save(scheduler.run_file(task_id), {"runs": runs[-scheduler.MAX_RUNS:]})


# --------------------------------------------------------------------------
# process execution
# --------------------------------------------------------------------------


def run_process(cmd: list[str], log: Log, deadline: float, env: dict[str, str] | None = None) -> int:
    """Run a command, streaming its output into the log; kill it when the
    deadline passes (returns 124) or the service is stopped."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, errors="replace")
    import selectors

    sel = selectors.DefaultSelector()
    sel.register(proc.stdout, selectors.EVENT_READ)
    timed_out = False
    try:
        while True:
            if time.monotonic() > deadline:
                timed_out = True
                proc.kill()
                break
            for key, _ in sel.select(timeout=1.0):
                line = key.fileobj.readline()
                if line:
                    log.raw(line.rstrip("\n"))
            if proc.poll() is not None:
                rest = proc.stdout.read()
                if rest:
                    log.raw(rest.rstrip("\n"))
                break
    except Aborted:
        proc.kill()
        raise
    finally:
        sel.close()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    return 124 if timed_out else proc.returncode


# --------------------------------------------------------------------------
# rsync + safety
# --------------------------------------------------------------------------


def _mount_containing(path: str) -> dict[str, Any] | None:
    best = None
    for m in remote_mounts._load():
        if path == m["mountpoint"] or path.startswith(m["mountpoint"] + "/"):
            if best is None or len(m["mountpoint"]) > len(best["mountpoint"]):
                best = m
    return best


def rsync_command(task: dict[str, Any]) -> list[str]:
    dest_mount = _mount_containing(task["dest"])
    dest_smb = (dest_mount and dest_mount["protocol"] == "smb") or task.get("_dest_protocol") == "smb"
    flags = RSYNC_PERMISSIVE_FLAGS if dest_smb else RSYNC_FULL_FLAGS
    rsync = system_tools.find_binary("rsync") or "rsync"
    # --no-inc-recursive: scan the whole tree first, so the overall percentage of
    # --info=progress2 is computed against the real total (with incremental
    # recursion the total grows while scanning and the percentage is wrong).
    cmd = [rsync, *flags, "--partial", "--human-readable", "--stats", "--info=name1,progress2", "--no-inc-recursive"]
    if task.get("delete"):
        cmd.append("--delete")
    for pattern in task.get("excludes", []):
        cmd.append(f"--exclude={pattern}")
    cmd += ["--", task["source"].rstrip("/") + "/", task["dest"].rstrip("/") + "/"]
    return cmd


def check_rsync_safety(task: dict[str, Any], log: Log) -> None:
    """Refuse to run when the paths look wrong. Most important: a remote
    mount that is not mounted is just an empty local directory - syncing
    into it fills the local disk, and mirroring FROM it would delete the
    whole destination."""
    for path in (task["source"], task["dest"]):
        m = _mount_containing(path)
        if m is not None and not remote_mounts.is_mounted(m):
            log.add(f"{path} is on remote mount '{m['name']}', which is not mounted")
            raise StepFailed("mount_missing")
    if not os.path.isdir(task["source"]):
        log.add(f"source directory does not exist: {task['source']}")
        raise StepFailed("source_missing")
    if task.get("delete"):
        try:
            empty = not any(True for _ in os.scandir(task["source"]))
        except OSError as exc:
            log.add(f"cannot read the source directory: {exc}")
            raise StepFailed("source_missing")
        if empty:
            log.add("the source directory is empty and 'delete' is on - refusing to wipe the destination")
            raise StepFailed("source_empty")
    try:
        os.makedirs(task["dest"], exist_ok=True)
    except OSError as exc:
        log.add(f"cannot create the destination: {exc}")
        raise StepFailed("dest_unwritable")


def do_rsync(task: dict[str, Any], log: Log, deadline: float) -> None:
    check_rsync_safety(task, log)
    cmd = rsync_command(task)
    log.add("rsync: " + " ".join(cmd[1:]))
    code = run_process(cmd, log, deadline)
    if code == 124:
        raise StepFailed("timeout")
    if code not in (0, 24):  # 24 = some source files vanished while copying: normal on a live disk
        log.add(f"rsync exited with code {code}")
        raise StepFailed("rsync_failed")
    log.add("rsync finished" + (" (some files vanished meanwhile)" if code == 24 else ""))


VERIFY_LOG_LIMIT = 200
_ITEMIZE_RE = re.compile(r"^(\*deleting|[<>ch.][fdLDS])")


def verify_command(task: dict[str, Any], repair: bool) -> list[str]:
    """rsync -c: compares whole-file checksums instead of size and time. "check" is a dry run
    that only lists what differs; "repair" copies the differing files from the source over
    the destination (never deleting - a mirror clean-up is the normal run's job)."""
    dest_mount = _mount_containing(task["dest"])
    dest_smb = (dest_mount and dest_mount["protocol"] == "smb") or task.get("_dest_protocol") == "smb"
    flags = RSYNC_PERMISSIVE_FLAGS if dest_smb else RSYNC_FULL_FLAGS
    rsync = system_tools.find_binary("rsync") or "rsync"
    cmd = [rsync, *flags, "--checksum", "--human-readable", "--no-inc-recursive", "--itemize-changes"]
    if repair:
        cmd.append("--partial")
    else:
        cmd.append("--dry-run")
        if task.get("delete"):
            cmd.append("--delete")
    for pattern in task.get("excludes", []):
        cmd.append(f"--exclude={pattern}")
    cmd += ["--", task["source"].rstrip("/") + "/", task["dest"].rstrip("/") + "/"]
    return cmd


def do_verify(task: dict[str, Any], log: Log, deadline: float, repair: bool) -> int:
    """Returns the number of differing entries (0 = identical). Raises StepFailed when rsync itself fails."""
    check_rsync_safety({**task, "delete": False}, log)
    cmd = verify_command(task, repair)
    log.add(("repair: " if repair else "check: ") + " ".join(cmd[1:]))
    log.tap, log.tap_limit = [], VERIFY_LOG_LIMIT
    try:
        code = run_process(cmd, log, deadline)
        lines = log.tap
    finally:
        log.tap = None
    if code == 124:
        raise StepFailed("timeout")
    if code not in (0, 24):
        log.add(f"rsync exited with code {code}")
        raise StepFailed("rsync_failed")
    differing = sum(1 for line in lines if _ITEMIZE_RE.match(line))
    if len(lines) > VERIFY_LOG_LIMIT:
        log.add(f"... {len(lines) - VERIFY_LOG_LIMIT} more lines not shown")
    log.add(f"{differing} file(s) differ" if differing else "no differences: source and destination are identical")
    return differing


# --------------------------------------------------------------------------
# other kinds
# --------------------------------------------------------------------------


def do_command(task: dict[str, Any], log: Log, deadline: float) -> None:
    log.add("command: " + task["command"][:200])
    code = run_process(["/bin/bash", "-c", task["command"]], log, deadline)
    if code == 124:
        raise StepFailed("timeout")
    if code != 0:
        log.add(f"command exited with code {code}")
        raise StepFailed("command_failed")


def do_system(task: dict[str, Any], log: Log, deadline: float, finish_before_reboot: Callable[[], None]) -> None:
    action = task["action"]
    if action == "scrub":
        from nas_monitor import health_schedule

        log.add(f"starting a scrub of {task['array']}")
        res = health_schedule.scrub_control(task["array"], "start")
        if not res.get("success"):
            log.add(f"scrub could not be started: {res.get('error_code')} {res.get('error_context', {})}")
            raise StepFailed("scrub_failed")
        log.add("scrub started (it runs in the background; progress is on the Alerts tab)")
    elif action == "smart_test":
        smartctl = system_tools.find_binary("smartctl")
        if smartctl is None:
            log.add("smartctl is not installed")
            raise StepFailed("smart_failed")
        log.add(f"starting a {task['test']} SMART self-test of /dev/{task['device']}")
        code, out, err = system_tools.run([smartctl, "-t", task["test"], f"/dev/{task['device']}"], timeout=30)
        log.raw((out or "") + (err or ""))
        if code != 0:
            raise StepFailed("smart_failed")
    else:
        log.add("restarting the system")
        finish_before_reboot()
        code, out, err = system_tools.run(["systemctl", "reboot"], timeout=30)
        if code != 0:
            log.add((err or out or f"systemctl exited {code}").strip())
            raise StepFailed("reboot_failed")


# --------------------------------------------------------------------------
# the remote-server routine
# --------------------------------------------------------------------------


class RemoteRoutine:
    def __init__(self, task: dict[str, Any], log: Log, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        self.task, self.log, self.sleep, self.clock = task, log, sleep, clock
        self.cfg = task["remote"]
        self.temp = "endpoint" in self.cfg
        self.set_mode = task["kind"] == "rsync_set"
        self.item_mount: dict[str, Any] | None = None    # the share of a set that is mounted right now
        self.unmount_bad = False                         # a share could not be unmounted: never pull the plug then
        if self.set_mode:
            # one server, many shares: the host record is only used for its address and ports
            first = next((i for i in task["items"]), None)
            self.mount = remote_mounts.endpoint_record(f"task-{task['id']}", {**self.cfg["endpoint"], "remote_path": first["remote_path"] if first else "x"})
        elif self.temp:
            # a remote location used only for this run: mounted in a private directory
            self.mount = remote_mounts.endpoint_record(f"task-{task['id']}", self.cfg["endpoint"])
        else:
            self.mount = remote_mounts.get_mount(self.cfg["mount_id"])
        self.woke = False
        self.mounted_by_us = False
        self.ports: list[int] = []

    def _ports(self) -> list[int]:
        m = self.mount
        ports: list[int] = []
        if m["protocol"] in remote_power.PORT_BY_PROTOCOL:
            ports.append(remote_power.PORT_BY_PROTOCOL[m["protocol"]])
        elif m["protocol"] == "sshfs":
            ports.append(int(m.get("ssh_port", 22)))
        if self.cfg.get("shutdown"):
            ports.append(int(self.cfg.get("ssh_port", 22)))
        return sorted(set(ports))

    def start(self) -> None:
        if self.mount is None:
            self.log.add("the remote disk used by this task no longer exists")
            raise StepFailed("mount_missing")
        host = self.mount["host"]
        self.ports = self._ports()
        if remote_power.host_up(host, self.ports):
            self.log.add(f"{host} is already up - it will be left on afterwards")
        elif not self.cfg.get("mac"):
            self.log.add(f"{host} does not answer and no MAC address is set for Wake-on-LAN - start it by hand")
            raise StepFailed("host_down")
        else:
            self.log.add(f"{host} is off - sending Wake-on-LAN to {self.cfg['mac']}")
            self.woke = True

            def wake() -> None:
                try:
                    sent = remote_power.send_wol(self.cfg["mac"])
                    self.log.add(f"magic packet sent ({sent} destinations)")
                except OSError as exc:
                    self.log.add(f"could not send the magic packet: {exc}")

            wake()
            last = {"t": self.clock()}

            def again() -> None:
                if self.clock() - last["t"] >= WOL_REPEAT_SECONDS:
                    last["t"] = self.clock()
                    wake()

            if not remote_power.wait_for(lambda: remote_power.services_ready(host, self.ports),
                                         self.cfg["boot_timeout"], interval=5, sleep=self.sleep, clock=self.clock,
                                         each_round=again):
                self.log.add(f"{host} did not come up within {self.cfg['boot_timeout']} s")
                raise StepFailed("wake_timeout")
            self.log.add(f"{host} is up - waiting {SETTLE_SECONDS} s for its services to settle")
            self.sleep(SETTLE_SECONDS)
        if self.set_mode:
            return    # the shares are mounted one by one by mount_item()
        if not remote_mounts.is_mounted(self.mount):
            res = remote_mounts.temp_mount(self.mount) if self.temp else remote_mounts.mount(self.mount["id"])
            if not res["success"]:
                self.log.add("mount failed: " + str(res.get("error_context", {}).get("detail", res.get("error_code"))))
                raise StepFailed("mount_failed")
            self.mounted_by_us = True
            self.log.add(f"mounted {self.mount['name']}")

    def mount_item(self, item: dict[str, Any], number: int) -> dict[str, Any]:
        """Mount one share of a set and return the rsync task for it (a normal single copy)."""
        rec = remote_mounts.endpoint_record(f"task-{self.task['id']}", {**self.cfg["endpoint"], "remote_path": item["remote_path"]},
                                            mountpoint=os.path.join(remote_mounts.RUN_MOUNT_DIR, f"task-{self.task['id']}-{number}"))
        res = remote_mounts.temp_mount(rec)
        if not res["success"]:
            self.log.add("mount failed: " + str(res.get("error_context", {}).get("detail", res.get("error_code"))))
            raise StepFailed("mount_failed")
        self.item_mount = rec
        self.log.add(f"mounted {rec['name']}")
        remote_side = rec["mountpoint"] + ("/" + item["subpath"].strip("/") if item["subpath"] else "")
        side = self.cfg["side"]
        local = item["local"]
        return {"id": self.task["id"], "kind": "rsync", "source": remote_side if side == "source" else local,
                "dest": remote_side if side == "dest" else local, "delete": item["delete"], "excludes": item["excludes"],
                "_dest_protocol": rec["protocol"] if side == "dest" else None}

    def unmount_item(self) -> str | None:
        rec, self.item_mount = self.item_mount, None
        if rec is None:
            return None
        res = remote_mounts.temp_unmount(rec)
        if res["success"]:
            self.log.add(f"unmounted {rec['name']}")
            return None
        self.log.add("unmount failed: " + str(res.get("error_context", {}).get("detail", "")))
        self.unmount_bad = True
        return "unmount_failed"

    def effective_task(self) -> dict[str, Any]:
        """The task with the remote side pointing into the temporary mount."""
        if not self.temp:
            return self.task
        side = self.cfg["side"]
        path = self.mount["mountpoint"] + self.task[side]
        return {**self.task, side: path, "_dest_protocol": self.mount["protocol"] if side == "dest" else None}

    def finish(self) -> str | None:
        """Unmount and shut down. Returns a failure reason, or None."""
        reason = self.unmount_item()
        if reason or self.unmount_bad:
            if self.woke:
                self.log.add("a share is still mounted - the server is not shut down")
            return "unmount_failed"
        if self.mount is not None and self.mounted_by_us:
            res = remote_mounts.temp_unmount(self.mount) if self.temp else remote_mounts.unmount(self.mount["id"])
            if res["success"]:
                self.log.add(f"unmounted {self.mount['name']}")
            else:
                self.log.add("unmount failed: " + str(res.get("error_context", {}).get("detail", "")))
                return "unmount_failed"
        if self.woke and self.cfg.get("shutdown") and self.mount is not None:
            reason = self._shutdown()
        elif self.woke:
            self.log.add("shutdown is off for this task - the server stays on")
        return reason

    def _shutdown(self) -> str | None:
        host = self.mount["host"]
        key = remote_mounts._ssh_key_path(self.cfg["ssh_key_user"])
        if key is None:
            self.log.add(f"account {self.cfg['ssh_key_user']} has no SSH key - cannot shut {host} down")
            return "shutdown_failed"
        self.log.add(f"shutting {host} down over SSH as {self.cfg['ssh_user']}")
        ok, detail = remote_power.ssh_shutdown(host, self.cfg["ssh_user"], self.cfg["ssh_port"], key,
                                               self.cfg.get("shutdown_command", "systemctl poweroff"))
        if not ok:
            self.log.add("shutdown command failed: " + detail)
            return "shutdown_failed"
        gone = remote_power.wait_for(lambda: not remote_power.host_up(host, self.ports), SHUTDOWN_CONFIRM_SECONDS,
                                     interval=5, sleep=self.sleep, clock=self.clock)
        if gone:
            self.log.add(f"{host} is down")
            return None
        self.log.add(f"{host} still answers {SHUTDOWN_CONFIRM_SECONDS} s after the shutdown command")
        return "shutdown_failed"


def item_label(item: dict[str, Any]) -> str:
    return item["remote_path"] + ("/" + item["subpath"].strip("/") if item["subpath"] else "")


def run_set(task: dict[str, Any], routine: RemoteRoutine, log: Log, deadline: float, results: list[dict[str, Any]],
            request: dict[str, Any] | None, clock: Callable[[], float]) -> str:
    """Goes through the shares of a set one by one. A failing share does not stop the others
    (unless the task says so); returns "" or the reason for the whole run to fail."""
    items = [i for i in task["items"] if i["enabled"] and (request is None or request["item"] in (None, i["id"]))]
    if not items:
        log.add("no enabled shares to process")
        return ""
    results.extend({"id": i["id"], "name": item_label(i), "status": "pending", "reason": ""} for i in items)
    failed = 0
    timed_out = False
    for n, (item, res) in enumerate(zip(items, results), start=1):
        if timed_out or (failed and task.get("stop_on_error")):
            res["status"] = "skipped"
            continue
        log.add(f"=== [{n}/{len(items)}] {res['name']} ===")
        res["status"] = "running"
        try:
            work = routine.mount_item(item, n)
            if request is None:
                do_rsync(work, log, deadline)
            else:
                verify_item(work, log, deadline, request["mode"])
            res["status"] = "ok"
        except StepFailed as exc:
            res["status"], res["reason"] = "failed", exc.reason
            failed += 1
            log.add(f"share {res['name']} failed: {exc.reason}")
            if exc.reason == "timeout":
                timed_out = True
        finally:
            bad = routine.unmount_item()
            if bad and res["status"] == "ok":
                res["status"], res["reason"] = "failed", bad
                failed += 1
    for res in results:
        if res["status"] in ("pending", "running"):
            res["status"] = "skipped"
    if timed_out:
        return "timeout"
    return "items_failed" if failed else ""


def verify_item(work: dict[str, Any], log: Log, deadline: float, mode: str) -> None:
    """check = report differences; repair = copy the differing files, then compare again."""
    if mode == "repair":
        do_verify(work, log, deadline, repair=True)
        log.add("repair done - comparing again")
    if do_verify(work, log, deadline, repair=False):
        raise StepFailed("verify_differences")


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------


def run_task(task_id: str, sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> int:
    task = scheduler.get_task(task_id)
    if task is None:
        print(f"task {task_id} does not exist", file=sys.stderr)
        return 1
    log = Log()
    started = _now_iso()
    base = {"started": started}

    lock_path = os.path.join(LOCK_DIR, f"nas-monitor-task-{task_id}.lock")
    lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.add("a previous run of this task is still going - this start is skipped")
        _append_run(task_id, {**base, "finished": _now_iso(), "status": "skipped", "reason": "already_running", "output": log.tail()})
        os.close(lock_fd)
        return 0

    request = scheduler.take_request(task_id) if task["kind"] in ("rsync", "rsync_set") else None
    if request:
        base["mode"] = request["mode"]
    log.open_live(scheduler.live_path(task_id))
    log.add("task started" if request is None else f"verification started ({request['mode']}): checksums are compared")
    _append_run(task_id, {**base, "status": "running", "output": ""})
    deadline = clock() + task["timeout_minutes"] * 60
    status, reason = "ok", ""
    routine: RemoteRoutine | None = None
    results: list[dict[str, Any]] = []
    finished_early = {"done": False}

    def on_term(signum, frame):
        raise Aborted()

    old = signal.signal(signal.SIGTERM, on_term)

    def finish_before_reboot() -> None:
        finished_early["done"] = True
        _append_run(task_id, {**base, "finished": _now_iso(), "status": "ok", "reason": "", "output": log.tail()})
        scheduler.finish_once(task_id)  # the reboot ends this process: switch a one-off task off first

    try:
        if task["kind"] == "rsync_set":
            routine = RemoteRoutine(task, log, sleep=sleep, clock=clock)
            routine.start()
            reason = run_set(task, routine, log, deadline, results, request, clock)
            if reason:
                status = "timeout" if reason == "timeout" else "failed"
        elif task["kind"] == "rsync":
            work = task
            if task.get("remote"):
                routine = RemoteRoutine(task, log, sleep=sleep, clock=clock)
                routine.start()
                work = routine.effective_task()
            if request is None:
                do_rsync(work, log, deadline)
            else:
                verify_item(work, log, deadline, request["mode"])
        elif task["kind"] == "command":
            do_command(task, log, deadline)
        else:
            do_system(task, log, deadline, finish_before_reboot)
    except StepFailed as exc:
        status, reason = ("timeout" if exc.reason == "timeout" else "failed"), exc.reason
    except Aborted:
        status, reason = "failed", "aborted"
        log.add("stopped by request")
    except Exception as exc:  # never leave a run without a verdict
        status, reason = "failed", "internal_error"
        log.add(f"unexpected error: {exc!r}")
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if routine is not None:
            try:
                bad = routine.finish()
            except Exception as exc:
                log.add(f"clean-up error: {exc!r}")
                bad = "internal_error"
            if bad and status == "ok":
                status, reason = "failed", bad
            elif bad:
                log.add(f"(clean-up problem: {bad})")
        signal.signal(signal.SIGTERM, old)
        for res in results:   # an item interrupted by a stop or a crash must not stay "running"
            if res["status"] == "running":
                res["status"], res["reason"] = "failed", reason or "aborted"
            elif res["status"] == "pending":
                res["status"] = "skipped"
        if finished_early["done"] and status != "ok":
            # the restart was announced as done but then failed: replace that verdict
            runs = scheduler.load_runs(task_id)
            state_store.save(scheduler.run_file(task_id), {"runs": runs[:-1]})
            finished_early["done"] = False
        if not finished_early["done"]:
            _append_run(task_id, {**base, "finished": _now_iso(), "status": status, "reason": reason, "output": log.tail(),
                                  **({"items": results} if results else {})})
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)
    if request is None:
        scheduler.finish_once(task_id)
    return 0 if status == "ok" else 1


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or not scheduler._ID_RE.match(argv[0]):
        print("usage: python -m nas_monitor.task_runner <task id>", file=sys.stderr)
        return 2
    return run_task(argv[0])


if __name__ == "__main__":
    sys.exit(main())
