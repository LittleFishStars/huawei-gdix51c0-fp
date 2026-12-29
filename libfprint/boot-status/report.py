#!/usr/bin/env python3
"""Print selected startup events. No device access and no raw journal output."""

import argparse
import json
import re
import subprocess
from pathlib import PurePath
from typing import NamedTuple

PRE = "mrgf-boot-v2 pre="
RESET = "mrgf-boot-v1 stage=before-reset"
POST = "mrgf-boot-v1 state="
NIBBLE = r"(?:[0-9]|1[0-5])"
BYTE = r"(?:[0-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-5])"
FIELDS = re.compile(
    rf"v4 pov_valid=([01]) available=({NIBBLE}) pov_count={NIBBLE}"
    rf" cleared={BYTE} wake_fp=[01] wake_ec=[01] captures={BYTE}"
)
STATE = rf"(?:invalid|unsupported version={BYTE}|{FIELDS.pattern})"
STATUS = re.compile(
    rf"mrgf-boot-v1 stage=(?:before-reset|verify-wait|contact)"
    rf"|{POST}(?:interrupted|{STATE})"
    rf"|{PRE}(?:skipped|busy|io|timeout|header|{STATE})"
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
                "_SYSTEMD_INVOCATION_ID"
            ),
            *filters,
        ],
        capture_output=True,
        timeout=12,
        check=False,
    )
    if result.returncode == 0:
        for line in result.stdout.splitlines():
            yield json.loads(line)


def previous_exit(boot):
    states = set()
    for event in journal(
        boot - 1, "_PID=1", "UNIT=poweroff.target", "UNIT=reboot.target"
    ):
        if event.get("JOB_RESULT") == "done":
            states.add(event["UNIT"])
    if states == {"poweroff.target"}:
        return "poweroff requested"
    if states == {"reboot.target"}:
        return "reboot requested"
    return "unknown"


def label(event):
    text = event.get("MESSAGE")
    if not isinstance(text, str):
        return None
    if (
        event.get("_SYSTEMD_UNIT") == "fprintd.service"
        and event.get("_EXE") == "/usr/lib/fprintd"
    ):
        match = STATUS.fullmatch(text)
        return match.group() if match else None
    exe = event.get("_EXE")
    if isinstance(exe, str) and PurePath(exe).name == "noctalia-greeter":
        return next((tag for phrase, tag in GREETER.items() if phrase in text), None)
    return None


def comparison(records):
    """Pair exactly one early sequence from this boot, never across a restart."""
    unknown = "Pre/post comparison unknown."
    if not any(row.tag.startswith(PRE) for row in records):
        return "Pre-reset state unknown (no pre-reset record)."
    if len(records) < 3:
        return unknown
    before, reset, after = records[:3]
    pid = before.pid
    if (
        not isinstance(pid, str)
        or not re.fullmatch(r"[1-9][0-9]*", pid)
        or not pid == reset.pid == after.pid
        or not isinstance(before.invocation, str)
        or not before.invocation
        or not before.invocation == reset.invocation == after.invocation
        or not before.stamp <= reset.stamp <= after.stamp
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


def report(boot):
    print(f"Boot {boot}, previous systemd exit: {previous_exit(boot)}")
    records = []
    for event in journal(
        boot,
        "--grep=mrgf-boot-v[12] |startup fingerprint |presented first frame",
        "_SYSTEMD_UNIT=fprintd.service",
        "+",
        "_COMM=noctalia-greete",
    ):
        stamp = int(event["__MONOTONIC_TIMESTAMP"])
        if not 0 <= stamp <= 120_000_000:
            continue
        tag = label(event)
        if tag:
            print(f"{stamp / 1_000_000:8.3f}s  {tag}")
            if tag.startswith("mrgf-boot-"):
                pid = event.get("_PID")
                invocation = event.get("_SYSTEMD_INVOCATION_ID")
                records.append(Observation(stamp, pid, invocation, tag))
    if records:
        print(comparison(records))
    else:
        print("No early MCU status record visible. Result unknown.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--boot", type=int, default=0, help="0 for current boot, -1 for previous"
    )
    args = parser.parse_args()
    if args.boot > 0:
        parser.error("Use zero or a negative boot offset.")
    try:
        report(args.boot)
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        raise SystemExit(
            "Boot report unavailable. Check journal access and boot history."
        ) from None
