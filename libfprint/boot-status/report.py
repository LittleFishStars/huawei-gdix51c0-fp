#!/usr/bin/env python3
"""Print selected startup events. No device access and no raw journal output."""

import argparse
import json
import os
import re
import stat
import subprocess
from itertools import pairwise
from pathlib import PurePath
from typing import NamedTuple

SELECTED_SLOT = "/var/lib/mrgf-fp-version-trial/slot/used"
BOOT_RECEIPT = rb"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\n"
INVOCATION_RECEIPT = rb"[0-9a-f]{32}\n"
NO_V3_READING = (
    "No v3 reading visible for the selected fprintd invocation. Result unknown. "
    "Check system journal access and retained boot history."
)
JOURNAL_ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired)
PRE = "mrgf-boot-v2 pre="
V3 = "mrgf-boot-v3 "
V3_PRE = V3 + "pre="
VERSION = V3 + "version="
AFTER_VERSION = V3 + "after-version="
RESET = "mrgf-boot-v1 stage=before-reset"
VERIFY_WAIT = "mrgf-boot-v1 stage=verify-wait"
CONTACT = "mrgf-boot-v1 stage=contact"
POST = "mrgf-boot-v1 state="
NIBBLE = r"(?:[0-9]|1[0-5])"
BYTE = r"(?:[0-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-5])"
FIELDS = re.compile(
    rf"v4 pov_valid=([01]) available=({NIBBLE}) pov_count={NIBBLE}"
    rf" cleared={BYTE} wake_fp=[01] wake_ec=[01] captures={BYTE}"
)
STATE = rf"(?:invalid|unsupported version={BYTE}|{FIELDS.pattern})"
V3_STATE = rf"(?:skipped|operation|cancelled|io|busy|timeout|header|{STATE})"
INVALID_VERSION = re.compile(rf"{VERSION}(?:invalid|ack-invalid|irq-low|reply-invalid)")
PROBE_PHASES = (PRE, V3_PRE, VERSION, AFTER_VERSION, RESET, POST)
STATUS = re.compile(
    rf"{RESET}|{VERIFY_WAIT}|{CONTACT}"
    rf"|{POST}(?:interrupted|{STATE})"
    rf"|{PRE}(?:skipped|busy|io|timeout|header|{STATE})"
    rf"|{V3}(?:pre|after-version)={V3_STATE}"
    rf"|{VERSION}(?:ok|busy|io|timeout|header|unsupported|cancelled)"
    rf"|{INVALID_VERSION.pattern}"
)
GREETER = {
    "presented first frame": "greeter-ready",
    "startup fingerprint request started": "automatic-request",
    "startup fingerprint conversation accepted by greetd": "conversation-accepted",
    "startup fingerprint conversation ended without login": "conversation-ended",
}


class Observation(NamedTuple):
    stamp: int
    pid: str | None
    invocation: str | None
    tag: str


def receipt_id(slot, name, pattern):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=slot)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Expected a regular receipt file")
        # One byte beyond the longest complete ID and its newline detects trailers.
        data = os.read(fd, 38)
    finally:
        os.close(fd)
    if not re.fullmatch(pattern, data):
        raise ValueError("Invalid selection receipt")
    return data[:-1].decode("ascii")


def selected_receipt():
    try:
        slot = os.open(SELECTED_SLOT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    try:
        boot = receipt_id(slot, "boot", BOOT_RECEIPT)
        invocation = receipt_id(slot, "invocation", INVOCATION_RECEIPT)
        return boot.replace("-", ""), invocation
    finally:
        os.close(slot)


def journal(boot, *filters):
    result = subprocess.run(
        [
            "/usr/bin/journalctl",
            "--no-pager",
            "--quiet",
            f"--boot={boot}",
            "--output=json",
            (
                "--output-fields=MESSAGE,_EXE,_SYSTEMD_UNIT,UNIT,JOB_RESULT,_PID,"
                "_SYSTEMD_INVOCATION_ID,_BOOT_ID"
            ),
            *filters,
        ],
        capture_output=True,
        timeout=12,
        check=False,
    )
    if result.returncode == 0:
        for line in result.stdout.splitlines():
            event = json.loads(line)
            if not isinstance(event, dict):
                raise TypeError("Expected a journal entry")
            yield event


def previous_exit(boot):
    states = set()
    selected = isinstance(boot, str)
    previous_boot = f"{boot}-1" if selected else boot - 1
    for event in journal(
        previous_boot, "_PID=1", "UNIT=poweroff.target", "UNIT=reboot.target"
    ):
        if selected:
            source = event.get("_BOOT_ID")
            if (
                event.get("_PID") != "1"
                or not isinstance(source, str)
                or not re.fullmatch(r"[0-9a-f]{32}", source)
                or source == boot
            ):
                continue
        unit = event.get("UNIT")
        if event.get("JOB_RESULT") == "done" and unit in (
            "poweroff.target",
            "reboot.target",
        ):
            states.add(unit)
    if states == {"poweroff.target"}:
        return "poweroff requested"
    if states == {"reboot.target"}:
        return "reboot requested"
    return "unknown"


def from_driver(event):
    return (
        event.get("_SYSTEMD_UNIT") == "fprintd.service"
        and event.get("_EXE") == "/usr/lib/fprintd"
    )


def label(event):
    text = event.get("MESSAGE")
    if not isinstance(text, str):
        return None
    if from_driver(event):
        match = STATUS.fullmatch(text)
        return match.group() if match else None
    exe = event.get("_EXE")
    if isinstance(exe, str) and PurePath(exe).name == "noctalia-greeter":
        return next((tag for phrase, tag in GREETER.items() if phrase in text), None)
    return None


def same_instance_in_order(records):
    first = records[0]
    return (
        isinstance(first.pid, str)
        and re.fullmatch(r"[1-9][0-9]*", first.pid) is not None
        and isinstance(first.invocation, str)
        and bool(first.invocation)
        and all(
            row.pid == first.pid and row.invocation == first.invocation
            for row in records
        )
        and all(a.stamp <= b.stamp for a, b in pairwise(records))
    )


def version_comparison(records):
    unknown = "Pre-reset version exchange comparison unknown."
    if len(records) < 4 or not same_instance_in_order(records):
        return unknown
    pre, version = records[:2]
    before = FIELDS.fullmatch(pre.tag.removeprefix(V3_PRE))
    if (
        not pre.tag.startswith(V3_PRE)
        or not before
        or before[1] != "1"
        or int(before[2]) == 0
    ):
        return unknown
    if version.tag == VERSION + "ok":
        after, reset = records[2:4]
        later = FIELDS.fullmatch(after.tag.removeprefix(AFTER_VERSION))
        if not after.tag.startswith(AFTER_VERSION) or not later:
            return unknown
        remaining = records[4:]
    elif INVALID_VERSION.fullmatch(version.tag):
        reset = records[2]
        remaining = records[3:]
        later = None
    else:
        return unknown
    if reset.tag != RESET:
        return unknown
    post = None
    if remaining and remaining[0].tag.startswith(POST):
        post = FIELDS.fullmatch(remaining[0].tag.removeprefix(POST))
        remaining = remaining[1:]
    if any(row.tag.startswith(PROBE_PHASES) for row in remaining):
        return unknown
    post_text = (
        f"Post-reset state  pov_valid={post[1]}  available={post[2]}"
        if post
        else "Post-reset state unknown."
    )
    if later is None:
        tail = tuple(row.tag for row in remaining)
        if not post or tail not in ((), (VERIFY_WAIT,), (VERIFY_WAIT, CONTACT)):
            return unknown
        return (
            "Version query failed. No after-version recheck was recorded "
            "before the first reset.\n"
            f"{post_text}\n{unknown}"
        )
    return (
        "Before/after version exchange (both before first reset)  "
        f"pov_valid={before[1]}->{later[1]}  available={before[2]}->{later[2]}\n"
        "This comparison covers only the stored MCU state across the version exchange.\n"
        f"{post_text}"
    )


def comparison(records, *, selected=False):
    """Pair exactly one early sequence from this boot, never across a restart."""
    if any(row.tag.startswith(V3) for row in records):
        return version_comparison(records)
    if selected:
        return NO_V3_READING
    unknown = "Pre/post comparison unknown."
    if not any(row.tag.startswith(PRE) for row in records):
        return "Pre-reset state unknown (no pre-reset record)."
    if len(records) < 3:
        return unknown
    before, reset, after = records[:3]
    if (
        not same_instance_in_order(records[:3])
        or not before.tag.startswith(PRE)
        or reset.tag != RESET
        or not after.tag.startswith(POST)
        or any(row.tag.startswith((PRE, POST, RESET)) for row in records[3:])
    ):
        return unknown
    pre = FIELDS.fullmatch(before.tag.removeprefix(PRE))
    post = FIELDS.fullmatch(after.tag.removeprefix(POST))
    if not pre or not post:
        return unknown
    return (
        f"Before/after reset  pov_valid={pre[1]}->{post[1]}  "
        f"available={pre[2]}->{post[2]}"
    )


def report(boot, *, invocation=None):
    selected = invocation is not None
    title = f"Boot {boot}"
    driver_filters = ()
    if selected:
        title = f"Selected boot {boot}, fprintd invocation {invocation}"
        driver_filters = (
            "_EXE=/usr/lib/fprintd",
            f"_SYSTEMD_INVOCATION_ID={invocation}",
        )
    try:
        exit_state = previous_exit(boot)
    except JOURNAL_ERRORS:
        if not selected:
            raise
        exit_state = "unknown"
    print(f"{title}, previous systemd exit: {exit_state}")
    records = []
    for event in journal(
        boot,
        "--grep=mrgf-boot-v[123] |startup fingerprint |presented first frame",
        "_SYSTEMD_UNIT=fprintd.service",
        *driver_filters,
        "+",
        "_COMM=noctalia-greete",
    ):
        driver = from_driver(event)
        if selected and (
            event.get("_BOOT_ID") != boot
            or (driver and event.get("_SYSTEMD_INVOCATION_ID") != invocation)
        ):
            continue
        try:
            stamp = int(event["__MONOTONIC_TIMESTAMP"])
        except (KeyError, TypeError, ValueError):
            if selected and not driver:  # Optional greeter timing.
                continue
            raise
        if not 0 <= stamp <= 120_000_000:
            continue
        tag = label(event)
        if tag is None:
            text = event.get("MESSAGE")
            if not driver or not isinstance(text, str):
                continue
            phase = next(
                (prefix for prefix in PROBE_PHASES if text.startswith(prefix)), None
            )
            if phase is None:
                continue
            # Keep this attempt in sequence without retaining or printing its contents.
            tag = phase + "?"
        # Other phases still participate in the selected invocation's ordering checks.
        elif not selected or not driver or tag.startswith((V3, RESET, POST)):
            print(f"{stamp / 1_000_000:8.3f}s  {tag}")
        if tag.startswith("mrgf-boot-"):
            pid = event.get("_PID")
            event_invocation = event.get("_SYSTEMD_INVOCATION_ID")
            records.append(Observation(stamp, pid, event_invocation, tag))
    if selected or records:
        print(comparison(records, selected=selected))
    else:
        print("No early MCU status record visible. Result unknown.")


def report_selected():
    try:
        receipt = selected_receipt()
    except PermissionError:
        print(
            "Permission required to read the version trial selection receipt. "
            "Result unknown."
        )
        return
    except (OSError, ValueError):
        print(
            "Version trial selection receipt incomplete or invalid. "
            "No reading. Result unknown."
        )
        return
    if receipt is None:
        print("No version trial boot selected (trial not installed or slot unused).")
        return
    boot, invocation = receipt
    try:
        report(boot, invocation=invocation)
    except JOURNAL_ERRORS:
        print(
            "Selected trial journal incomplete or unreadable. Result unknown. "
            "Check system journal access and retained boot history."
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--boot", type=int, default=0, help="0 for current boot, -1 for previous"
    )
    modes.add_argument(
        "--selected",
        action="store_true",
        help="read the recorded one-time version trial",
    )
    args = parser.parse_args(argv)
    if args.selected:
        report_selected()
        return
    if args.boot > 0:
        parser.error("Use zero or a negative boot offset.")
    try:
        report(args.boot)
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        raise SystemExit(
            "Boot report unavailable. Check journal access and boot history."
        ) from None


if __name__ == "__main__":
    main()
