"""
nas_monitor.raid_mutate
--------------------------
Mutating RAID array operations - the write counterpart to
monitor.get_raid_arrays() (read-only detection/health). Deliberately
narrow for now: only CREATING a new array from disks that are
genuinely free. Formatting the resulting array and mounting it reuses
disk_mutate's own format_disk()/mount_disk() unchanged - an mdadm array
device (/dev/mdX) is just another block device to lsblk/mkfs/mount, so
there's no reason to duplicate that machinery here.

Returns as soon as mdadm accepts the command - the actual initial sync
runs in the background at the kernel level and is already tracked the
same way an ordinary resync is (monitor.get_raid_arrays()'s
progress_percent/progress_action, polled by the existing UI). No
separate async job system needed for this: mdadm --create itself only
takes a few seconds, it's the sync afterward that's long, and that part
was already being watched before this feature existed.
"""

from __future__ import annotations

import os
import tempfile
from typing import Any

from nas_monitor import system_tools, errors, monitor, disk_mutate, disk_labels

# Minimum device count each level needs to be created at all. mdadm
# itself enforces this, but with inconsistent, sometimes-cryptic error
# text per level ("level 6 needs at least 4 devices" vs a generic
# failure depending on version) - validating here first gives one
# clear, uniform error instead, before ever invoking mdadm.
#
# RAID3 deliberately absent - not supported by mdadm at all (confirmed
# via research earlier in this project, see disk_mutate/monitor notes).
MIN_DEVICES_FOR_LEVEL = {
    "0": 2,
    "1": 2,
    "4": 3,
    "5": 3,
    "6": 4,
    "10": 4,
}

# RAID0 and linear have no redundancy at all - mdadm's own docs are
# explicit about this: "RAID0 or Linear never have missing, spare, or
# failed drives, so there is nothing to monitor." A live member can
# never be hot-removed from either (the kernel refuses with "Device or
# resource busy" - there's no degraded state to fall back to, only
# "every member present" or "the whole array is gone"), and there's
# nothing a Repair/add-a-replacement-disk action could mean either.
# Both buttons are hidden client-side for these levels (see
# dashboard.js), but this is the actual, permanent backend guard - the
# real answer for someone swapping a disk here is deleting the whole
# array (see delete_raid_array) and recreating it with the new set.
NON_REDUNDANT_LEVELS = {"raid0", "linear"}

# Levels that can have a hot spare and a write-intent bitmap - exactly
# the redundant ones (RAID0 has nothing to spare for or to resync).
REDUNDANT_CREATE_LEVELS = {"1", "4", "5", "6", "10"}

# Where Debian keeps the array definitions mdadm assembles at boot (also
# copied into the initramfs, which is why update-initramfs is needed).
MDADM_CONF = "/etc/mdadm/mdadm.conf"


def _next_array_name() -> str:
    """First /dev/mdN not already in use, starting from md0."""
    existing = {arr["name"] for arr in monitor.get_raid_arrays()}
    i = 0
    while f"md{i}" in existing:
        i += 1
    return f"md{i}"


def create_raid_array(devices: list[str], level: str, spares: list[str] | None = None, bitmap: bool = False) -> dict[str, Any]:
    """devices are whole-disk paths (e.g. "/dev/sdb") - unlike
    format_disk(), which always partitions a single disk, a RAID
    member conventionally uses the whole device directly (a common,
    supported mdadm pattern, and simpler than a partition-per-member
    step that adds nothing here). Every device must be a genuinely
    free, manageable disk - not the boot disk, not already a RAID
    member, not carrying a filesystem already (that needs an explicit
    Wipe first, same as any other destructive disk operation in this
    tool - creating an array is exactly that: destructive).

    A device may also be another, already-existing RAID array's own
    path (e.g. "/dev/md0") - nested RAID (his real scenario: mirroring
    two existing RAID0 arrays into a RAID1 on top) is a genuinely
    supported mdadm pattern, mdadm doesn't care whether a --create
    argument is a physical disk or another md device, and the same
    free-device checks below (no fstype, not mounted, not already a
    member of something else) apply to an array exactly the way they
    apply to a disk."""
    result: dict[str, Any] = {"success": False}
    spares = list(spares or [])

    if level not in MIN_DEVICES_FOR_LEVEL:
        return errors.fail(result, "raid.unsupported_level", level=level)

    min_needed = MIN_DEVICES_FOR_LEVEL[level]
    if len(devices) < min_needed:
        return errors.fail(result, "raid.not_enough_devices", level=level, needed=min_needed, given=len(devices))
    if len(set(devices + spares)) != len(devices) + len(spares):
        return errors.fail(result, "raid.duplicate_device")
    if spares and level not in REDUNDANT_CREATE_LEVELS:
        return errors.fail(result, "raid.spare_not_supported", level=level)
    if bitmap and level not in REDUNDANT_CREATE_LEVELS:
        return errors.fail(result, "raid.bitmap_not_supported", level=level)

    known = {d["path"]: d for d in disk_mutate.list_manageable_disks() + disk_mutate.list_manageable_raid_arrays()}
    for device in devices + spares:
        disk = known.get(device)
        if disk is None:
            return errors.fail(result, "raid.unknown_device", device=device)
        if disk.get("fstype") or disk.get("mounted") or disk.get("is_raid_member"):
            return errors.fail(result, "raid.device_not_free", device=device)
        if disk.get("transport") == "raid":
            # An array still mid-initial-sync, or already degraded, is
            # not a stable building block - real report: a RAID6 he'd
            # just started creating (not finished settling, not
            # degraded either - just busy) showed up as pickable for
            # nesting into a brand new array on top of it. No real
            # system builds on top of an array that isn't done with
            # its own business yet, and building on a degraded one
            # means inheriting a foundation that's already lost
            # redundancy instead of fixing it first.
            if disk.get("is_syncing") or disk.get("is_degraded"):
                return errors.fail(result, "raid.source_array_not_stable", device=device)
            # Nested RAID is a well-established pattern, but only with
            # RAID0 or RAID1 as the OUTER level - that's what RAID 10
            # (0 over 1), RAID 01 (1 over 0), RAID 50 (0 over 5), and
            # RAID 60 (0 over 6) actually are; no storage vendor or
            # mdadm convention treats RAID4/5/6/10 itself as a valid
            # outer wrapper around other arrays - it doesn't correspond
            # to any recognized topology, just parity math computed
            # over opaque "big disks" with no real benefit over
            # building it flat from the raw disks underneath.
            if level not in ("0", "1"):
                return errors.fail(result, "raid.nested_outer_level_must_be_0_or_1", level=level, device=device)
        # Striping (RAID0) over a device that is ITSELF already a
        # non-redundant array (RAID0 or linear) - stripe-of-a-stripe -
        # is mathematically identical to one flat RAID0 across all the
        # underlying disks directly, with zero benefit and one more
        # layer to manage and lose sleep over. His explicit reaction on
        # noticing the picker allowed this. Striping over a REDUNDANT
        # array (RAID0 over two RAID1 mirrors - real "1+0"/"10-style"
        # topology) is a completely different, genuinely useful case
        # and stays allowed - this only rejects the pointless one.
        if level == "0" and disk.get("transport") == "raid" and (disk.get("level") or "").lower() in NON_REDUNDANT_LEVELS:
            return errors.fail(result, "raid.pointless_stripe_of_stripe", device=device)

    mdadm_path = system_tools.find_binary("mdadm")
    if mdadm_path is None:
        return errors.tool_missing(result, "mdadm")

    array_name = _next_array_name()
    cmd = [
        mdadm_path, "--create", f"/dev/{array_name}",
        f"--level={level}", f"--raid-devices={len(devices)}",
        "--metadata=1.2", "--run",
    ]
    if spares:
        cmd.append(f"--spare-devices={len(spares)}")
    if bitmap:
        cmd.append("--bitmap=internal")
    cmd += devices + spares
    code, out, err = system_tools.run(cmd, timeout=60)
    if code != 0:
        return errors.command_failed(result, err, out, code, "mdadm")

    result["success"] = True
    result["name"] = array_name
    result["path"] = f"/dev/{array_name}"
    return result


def persist_config() -> list[dict[str, Any]]:
    """Makes the CURRENT set of running arrays survive a reboot: rewrites
    the ARRAY lines of /etc/mdadm/mdadm.conf from `mdadm --detail --scan`
    (keeping every other line - MAILADDR, DEVICE, comments - untouched)
    and refreshes the initramfs, which carries its own copy of that file.

    Without this, Debian still auto-assembles the arrays at boot, but
    under whatever name it picks (md127, md126...) instead of the md0 we
    created - and this app keys mount points, labels and shares on the
    array name, so a renamed array silently orphans all of them. The
    ARRAY /dev/mdN UUID=... lines pin the name.

    Never raises and never fails the operation that called it: the array
    itself is already created/removed by then. Problems come back as
    warnings (raid.persist_*), and a missing update-initramfs (a non-
    Debian system) is simply skipped. Called after create AND delete -
    a stopped array no longer shows up in the scan, so its stale line is
    dropped from the file too."""
    warnings: list[dict[str, Any]] = []

    mdadm_path = system_tools.find_binary("mdadm")
    if mdadm_path is None:
        return warnings

    code, out, err = system_tools.run([mdadm_path, "--detail", "--scan"], timeout=30)
    if code != 0:
        warnings.append({"code": "raid.persist_scan_failed", "context": {"detail": (err or out or "").strip()}})
        return warnings
    array_lines = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("ARRAY")]

    try:
        try:
            with open(MDADM_CONF, encoding="utf-8") as fh:
                kept = [ln.rstrip("\n") for ln in fh if not ln.lstrip().startswith("ARRAY")]
        except FileNotFoundError:
            kept = []
        while kept and not kept[-1].strip():
            kept.pop()
        content = "\n".join(kept + ([""] if kept else []) + array_lines) + "\n"

        conf_dir = os.path.dirname(MDADM_CONF)
        os.makedirs(conf_dir, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=conf_dir, prefix=".mdadm.conf.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
            os.chmod(tmp_path, 0o644)
            os.replace(tmp_path, MDADM_CONF)
        except BaseException:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise
    except OSError as exc:
        warnings.append({"code": "raid.persist_write_failed", "context": {"detail": str(exc)}})
        return warnings

    initramfs_path = system_tools.find_binary("update-initramfs")
    if initramfs_path is not None:
        icode, iout, ierr = system_tools.run([initramfs_path, "-u"], timeout=300)
        if icode != 0:
            warnings.append({"code": "raid.initramfs_failed", "context": {"detail": (ierr or iout or "").strip()}})
    return warnings


def detach_member(array_name: str, device: str) -> dict[str, Any]:
    """Removes a disk from a RAID array - mdadm requires a member to be
    marked failed before it can be removed, so this does both in
    sequence (his explicit want: a per-member "Detach" action, for
    deliberately pulling a disk rather than waiting for it to fail on
    its own - e.g. before physically swapping it out). The array
    itself keeps running afterward on its remaining members, degraded
    by one - this never touches the array as a whole, only this one
    member's participation in it. --fail is allowed to no-op (a
    disk that's already gone/marked failed has nothing left to fail);
    only --remove actually failing is treated as an error. The freed
    disk's old RAID superblock is zeroed afterward too, so it comes
    back as a genuinely free disk immediately - not still flagged
    linux_raid_member and invisible to Repair's picker until a
    separate manual Wipe."""
    result: dict[str, Any] = {"success": False}

    arrays = {arr["name"]: arr for arr in monitor.get_raid_arrays()}
    arr = arrays.get(array_name)
    if arr is not None and (arr.get("level") or "").lower() in NON_REDUNDANT_LEVELS:
        return errors.fail(result, "raid.no_redundancy", level=arr.get("level"))

    mdadm_path = system_tools.find_binary("mdadm")
    if mdadm_path is None:
        return errors.tool_missing(result, "mdadm")

    array_path = f"/dev/{array_name}"
    system_tools.run([mdadm_path, "--manage", array_path, "--fail", device], timeout=30)
    code, out, err = system_tools.run([mdadm_path, "--manage", array_path, "--remove", device], timeout=30)
    if code != 0:
        return errors.command_failed(result, err, out, code, "mdadm")

    # mdadm has now genuinely let go of the device, but its on-disk
    # superblock still says "I'm part of this array" - lsblk (and every
    # "is this disk free?" check in this app) would keep reporting it as
    # linux_raid_member and refuse to treat it as available, even though
    # the array itself no longer references it. A real report: after
    # Detach there was no way to get the freed disk back into Repair's
    # picker without a separate manual Wipe first - not obvious, and
    # inconsistent with delete_raid_array, which already zeroes every
    # member's superblock on the way out. Best-effort: the detach itself
    # already succeeded (the part that matters), so a failure here is
    # surfaced as a warning, not a reason to report the whole action failed.
    warnings = []
    zcode, zout, zerr = system_tools.run([mdadm_path, "--zero-superblock", device], timeout=30)
    if zcode != 0:
        warnings.append({"code": "raid.zero_superblock_failed", "context": {"device": device, "detail": (zerr or zout or "").strip()}})

    result["success"] = True
    if warnings:
        result["warnings"] = warnings
    return result


def add_member(array_name: str, device: str) -> dict[str, Any]:
    """Adds a disk to an existing array - the repair/replace flow (his
    real scenario: an array missing a disk, wanting to add a new one
    back in). mdadm automatically starts rebuilding onto it if the
    array is currently degraded; if the array's already at full
    strength, it's added as a spare instead. The device must be
    genuinely free - the same checks create_raid_array uses, since
    adding a disk that still has real data on it would destroy that
    data without any of that function's up-front confirmation."""
    result: dict[str, Any] = {"success": False}

    arrays = {arr["name"]: arr for arr in monitor.get_raid_arrays()}
    arr = arrays.get(array_name)
    if arr is not None and (arr.get("level") or "").lower() in NON_REDUNDANT_LEVELS:
        return errors.fail(result, "raid.no_redundancy", level=arr.get("level"))

    known = {d["path"]: d for d in disk_mutate.list_manageable_disks()}
    disk = known.get(device)
    if disk is None:
        return errors.fail(result, "raid.unknown_device", device=device)
    if disk.get("fstype") or disk.get("mounted") or disk.get("is_raid_member"):
        return errors.fail(result, "raid.device_not_free", device=device)

    mdadm_path = system_tools.find_binary("mdadm")
    if mdadm_path is None:
        return errors.tool_missing(result, "mdadm")

    array_path = f"/dev/{array_name}"
    code, out, err = system_tools.run([mdadm_path, "--manage", array_path, "--add", device], timeout=30)
    if code != 0:
        return errors.command_failed(result, err, out, code, "mdadm")

    result["success"] = True
    return result


def delete_raid_array(array_name: str) -> dict[str, Any]:
    """Fully tears the array down: mdadm --stop, then --zero-superblock
    on every member so the kernel/mdadm genuinely stop recognizing them
    as part of anything - not just "stopped" while still carrying RAID
    metadata that would make them reappear as an (inactive) array on
    the next boot or --assemble --scan. After this, every former member
    is a plain, free disk again, ready to be formatted or put in a
    different array. Deliberately requires the array to already be
    unmounted first - same layering as the rest of this module: the
    share cascade + actual unmount is app.py's job (it already owns
    that for plain disks too), this function's only concern is the
    mdadm/disk teardown itself once nothing depends on the array's
    filesystem anymore."""
    result: dict[str, Any] = {"success": False}

    arrays = {arr["name"]: arr for arr in monitor.get_raid_arrays()}
    arr = arrays.get(array_name)
    if arr is None:
        return errors.fail(result, "raid.unknown_array", array=array_name)

    array_path = f"/dev/{array_name}"
    manageable = {a["name"]: a for a in disk_mutate.list_manageable_raid_arrays()}
    if manageable.get(array_name, {}).get("mounted"):
        return errors.fail(result, "raid.still_mounted", array=array_name)

    mdadm_path = system_tools.find_binary("mdadm")
    if mdadm_path is None:
        return errors.tool_missing(result, "mdadm")

    member_devices = [dev["device"] for dev in (arr.get("devices") or []) if dev.get("device")]

    code, out, err = system_tools.run([mdadm_path, "--stop", array_path], timeout=30)
    if code != 0:
        return errors.command_failed(result, err, out, code, "mdadm")

    # The array itself is already stopped and gone at this point - the
    # part that actually matters - so a single member's zero-superblock
    # failing must never make the whole operation look like it failed
    # when it substantively already succeeded. Surfaced as a warning
    # instead: that one disk may still show up as an (inactive) RAID
    # member until it's wiped by hand.
    warnings = []
    for device in member_devices:
        zcode, zout, zerr = system_tools.run([mdadm_path, "--zero-superblock", device], timeout=30)
        if zcode != 0:
            warnings.append({"code": "raid.zero_superblock_failed", "context": {"device": device, "detail": (zerr or zout or "").strip()}})

    disk_labels.set_label(array_name, "")

    result["success"] = True
    result["members"] = member_devices
    if warnings:
        result["warnings"] = warnings
    return result
