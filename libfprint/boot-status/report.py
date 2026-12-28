#!/usr/bin/env python3
"""Print selected startup events. No device access and no raw journal output."""

import argparse
import json
import re
import subprocess
from pathlib import PurePath

STATUS = re.compile(
    r"mrgf-boot-v1 (?:stage=(?:before-reset|verify-wait|contact)"
    r"|state=(?:invalid|interrupted|unsupported version=[0-9]{1,3}"
    r"|v4 pov_valid=[01] available=[0-9]{1,2} pov_count=[0-9]{1,2}"
    r" cleared=[0-9]{1,3} wake_fp=[01] wake_ec=[01] captures=[0-9]{1,3}))"
)
GREETER = {
    "presented first frame": "greeter-ready",
    "startup fingerprint request started": "automatic-request",
    "startup fingerprint conversation accepted by greetd": "conversation-accepted",
    "startup fingerprint conversation ended without login": "conversation-ended",
}


def journal(boot, *filters):
    result = subprocess.run(
        [
            "/usr/bin/journalctl",
            "--no-pager",
            "--quiet",
            f"--boot={boot}",
            "--output=json",
            "--output-fields=MESSAGE,_EXE,_SYSTEMD_UNIT,UNIT,JOB_RESULT,_PID",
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
    if PurePath(event.get("_EXE", "")).name == "noctalia-greeter":
        return next((tag for phrase, tag in GREETER.items() if phrase in text), None)
    return None


def report(boot):
    print(f"Boot {boot}, previous systemd exit: {previous_exit(boot)}")
    seen = False
    for event in journal(
        boot,
        "--grep=mrgf-boot-v1 |startup fingerprint |presented first frame",
        "_SYSTEMD_UNIT=fprintd.service",
        "+",
        "_COMM=noctalia-greete",
    ):
        seconds = int(event["__MONOTONIC_TIMESTAMP"]) / 1_000_000
        if seconds > 120:
            continue
        tag = label(event)
        if tag:
            print(f"{seconds:8.3f}s  {tag}")
            seen |= tag.startswith("mrgf-boot-v1 state=")
    if not seen:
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
