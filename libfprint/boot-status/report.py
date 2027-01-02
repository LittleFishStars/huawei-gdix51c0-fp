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
PHASES_SLOT = "/var/lib/mrgf-fp-version-phases/slot/used"
RETRY_SLOT = "/var/lib/mrgf-fp-retry-empty/slot/used"
COUNTERS_SLOT = "/var/lib/mrgf-fp-pov-counters/slot/used"
ACK_FLAGS_SLOT = "/var/lib/mrgf-fp-ack-flags/slot/used"
ACK_EARLY_SLOT = "/var/lib/mrgf-fp-ack-early/slot/used"
BOOT_RECEIPT = rb"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\n"
INVOCATION_RECEIPT = rb"[0-9a-f]{32}\n"
NO_V3_READING = (
    "No v3 reading visible for the selected fprintd invocation. Result unknown. "
    "Check system journal access and retained boot history."
)
JOURNAL_ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired)
PRE = "mrgf-boot-v2 pre="
V3 = "mrgf-boot-v3 "
BOOT_MARKERS = ("mrgf-boot-v1 ", "mrgf-boot-v2 ", V3)
V3_PRE = V3 + "pre="
CHECK = V3 + "check="
ACK_FLAGS_BYTE = re.compile(CHECK + r"ack-flags observed=(0x(?!07)[0-9a-f]{2})")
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
COUNTER_STATE = re.compile(
    rf"(?:{PRE}|{V3_PRE}|{AFTER_VERSION}|{POST}){FIELDS.pattern}"
    rf" procedure={BYTE} touch_accident=(?:[0-9]|[1-9][0-9]|1[01][0-9]|12[0-7])"
    rf" up_stop={BYTE} down_stop={BYTE} sensor_timeout={BYTE} master_timeout={BYTE}"
)
STATE = rf"(?:invalid|unsupported version={BYTE}|{FIELDS.pattern})"
V3_STATE = rf"(?:skipped|operation|cancelled|io|busy|timeout|header|{STATE})"
PHASE_FAILURES = {
    "ack-invalid": "The six-byte ACK failed inner decoding or a field check.",
    "irq-low": "IRQ was sampled low after a valid ACK, before reading the version reply.",
    "reply-invalid": "The version reply failed inner decoding or a command or length check.",
}
VERSION_CHECKS = {
    "ack-invalid": {
        "ack-length": "The ACK inner length check failed.",
        "ack-checksum": "The ACK checksum did not match.",
        "ack-command": "The ACK command code was unexpected.",
        "ack-echo": "The ACK did not echo the version command.",
        "ack-flags": "The ACK flags differed from the expected value.",
    },
    "reply-invalid": {
        "reply-length": "The version reply inner length check failed.",
        "reply-checksum": "The version reply checksum did not match.",
        "reply-command": "The version reply carried an unexpected command code.",
    },
}
CHECK_NAMES = "|".join(name for checks in VERSION_CHECKS.values() for name in checks)
INVALID_VERSION = re.compile(rf"{VERSION}(?:invalid|{'|'.join(PHASE_FAILURES)})")
PROBE_PHASES = (PRE, V3_PRE, CHECK, VERSION, AFTER_VERSION, RESET, POST)
STATUS = re.compile(
    rf"{RESET}|{VERIFY_WAIT}|{CONTACT}"
    rf"|{POST}(?:interrupted|{STATE})"
    rf"|{PRE}(?:skipped|busy|io|timeout|header|{STATE})"
    rf"|{V3}(?:pre|after-version)={V3_STATE}"
    rf"|{CHECK}(?:{CHECK_NAMES})"
    rf"|{VERSION}(?:ok|busy|io|timeout|header|unsupported|cancelled)"
    rf"|{INVALID_VERSION.pattern}"
)
GREETER = {
    "presented first frame": "greeter-ready",
    "startup fingerprint request started": "automatic-request",
    "startup fingerprint conversation accepted by greetd": "conversation-accepted",
    "startup fingerprint conversation ended without login": "conversation-ended",
}
GREETER_CANCEL = "[DBG] [greeter-surface] greetd reply to cancel_session: success"
STARTUP_ID = "b07a249cd024414a82dd00cd181378ff"  # SD_MESSAGE_STARTUP_FINISHED
SECONDS = r"[0-9]{1,3}(?:\.[0-9]{1,3})?"
STARTUP = re.compile(
    rf"Startup finished in ({SECONDS})s \(firmware\) \+ ({SECONDS})s \(loader\) \+ "
    rf"{SECONDS}m?s \(kernel\) \+ (?:{SECONDS}m?s \(initrd\) \+ )?"
    rf"{SECONDS}m?s \(userspace\) = {SECONDS}s\."
)


class Trial(NamedTuple):
    slot: str
    description: str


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


def selected_receipt(path):
    try:
        slot = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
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
                "_SYSTEMD_INVOCATION_ID,_BOOT_ID,MESSAGE_ID"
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


def label(event, *, counters=False, ack_flags=False):
    text = event.get("MESSAGE")
    if not isinstance(text, str):
        return None
    if from_driver(event):
        match = STATUS.fullmatch(text)
        if not match and counters:
            match = COUNTER_STATE.fullmatch(text)
        if not match and ack_flags:
            match = ACK_FLAGS_BYTE.fullmatch(text)
        return match.group() if match else None
    exe = event.get("_EXE")
    if text == GREETER_CANCEL and exe in (
        "/opt/noctalia-fingerprint/noctalia-greeter",
        "/usr/bin/noctalia-greeter",
    ):
        # This is a session event. It says nothing about the authentication method.
        return "greeter-session-cancelled"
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


def ineligible_version_pre(tag):
    if tag.startswith(V3_PRE):
        state = FIELDS.fullmatch(tag.removeprefix(V3_PRE))
        if state and (state[1] == "0" or state[2] == "0"):
            return state
    return None


def post_reset_state(records):
    if len(records) < 2:
        return None
    reset, post, *tail = records
    if reset.tag != RESET or not post.tag.startswith(POST):
        return None
    if tuple(row.tag for row in tail) not in (
        (),
        (VERIFY_WAIT,),
        (VERIFY_WAIT, CONTACT),
    ):
        return None
    return FIELDS.fullmatch(post.tag.removeprefix(POST))


def confirmed_post_reset(records):
    state = post_reset_state(records)
    if state:
        return f"Post-reset state  pov_valid={state[1]}  available={state[2]}"
    return None


def require_empty_phases_boot(*, journal_files=()):
    """Require the selected 74 invocation, with two confirmed 0/0 observations."""
    # When supplied, use the same closed set of system journals for both queries.
    files = tuple(f"--file={path}" for path in journal_files)
    try:
        receipt = selected_receipt(PHASES_SLOT)
        if receipt is None:
            raise ValueError("missing receipt")
        boot, invocation = receipt
        exits = list(
            journal(
                f"{boot}-1",
                *files,
                "_PID=1",
                "JOB_RESULT=done",
                "UNIT=poweroff.target",
                "UNIT=reboot.target",
            )
        )
        if len(exits) != 1 or not (
            exits[0].get("_PID") == "1"
            and exits[0].get("UNIT") == "poweroff.target"
            and exits[0].get("JOB_RESULT") == "done"
            and exits[0].get("_BOOT_ID") != boot
            and re.fullmatch(r"[0-9a-f]{32}", exits[0].get("_BOOT_ID", ""))
        ):
            raise ValueError("missing or ambiguous poweroff")
        records = []
        for event in journal(
            boot,
            *files,
            # Include unknown versions so an unexpected step cannot disappear.
            "--grep=^mrgf-boot-",
            "_SYSTEMD_UNIT=fprintd.service",
            "_EXE=/usr/lib/fprintd",
            f"_SYSTEMD_INVOCATION_ID={invocation}",
        ):
            tag = label(event)
            stamp = event["__MONOTONIC_TIMESTAMP"]
            if not (
                from_driver(event)
                and event.get("_BOOT_ID") == boot
                and event.get("_SYSTEMD_INVOCATION_ID") == invocation
                and tag
                and re.fullmatch(r"[0-9]{1,9}", stamp)
                and int(stamp) <= 120_000_000
            ):
                raise ValueError("ambiguous driver record")
            records.append(Observation(int(stamp), event.get("_PID"), invocation, tag))
    except JOURNAL_ERRORS as error:
        raise ValueError(
            "未能核实细分实验回执、关机或驱动记录，请检查 --selected-phases 和系统日志"
        ) from error
    before = ineligible_version_pre(records[0].tag) if records else None
    after = post_reset_state(records[1:])
    if not (
        before
        and after
        and before.groups() == after.groups() == ("0", "0")
        and same_instance_in_order(records)
    ):
        raise ValueError(
            "细分实验缺少同次调用中复位前后均为 0/0 的完整记录，请查看 --selected-phases"
        )
    return receipt


def version_comparison(records, *, phases=False, allow_observed=False):
    unknown = "Pre-reset version exchange comparison unknown."
    if phases and any(row.tag == VERSION + "invalid" for row in records):
        return (
            "Legacy v3 version=invalid recorded. Attribution to the selected "
            f"version-phases trial is unsupported.\n{unknown}"
        )
    if len(records) < 3 or not same_instance_in_order(records):
        return unknown
    gated = ineligible_version_pre(records[0].tag)
    if gated:
        post_text = confirmed_post_reset(records[1:])
        if not post_text:
            return unknown
        return (
            "Pre-reset version query skipped. It requires pov_valid=1 and at least one available frame.\n"
            f"Pre-reset state  pov_valid={gated[1]}  available={gated[2]}\n{post_text}"
        )
    if len(records) < 4:
        return unknown
    pre, version, *following = records
    before = FIELDS.fullmatch(pre.tag.removeprefix(V3_PRE))
    if not pre.tag.startswith(V3_PRE) or not before:
        return unknown
    detail = None
    if version.tag.startswith(CHECK):
        check = version.tag
        version, *following = following
        if allow_observed and (observed := ACK_FLAGS_BYTE.fullmatch(check)):
            if version.tag != VERSION + "ack-invalid":
                return unknown
            detail = f"The observed ACK flags were {observed[1]} (expected 0x07)."
        else:
            checks = VERSION_CHECKS.get(version.tag.removeprefix(VERSION), {})
            detail = checks.get(check.removeprefix(CHECK))
        if detail is None:
            return unknown
    if INVALID_VERSION.fullmatch(version.tag):
        post_text = confirmed_post_reset(following)
        if not post_text:
            return unknown
        failure = "Version query failed."
        detail = detail or PHASE_FAILURES.get(version.tag.removeprefix(VERSION))
        if detail:
            failure += f" {detail}"
        return (
            f"{failure} No after-version recheck was recorded before the first reset.\n"
            f"{post_text}\n{unknown}"
        )
    if version.tag != VERSION + "ok":
        return unknown
    after, reset, *remaining = following
    later = FIELDS.fullmatch(after.tag.removeprefix(AFTER_VERSION))
    if not after.tag.startswith(AFTER_VERSION) or not later or reset.tag != RESET:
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
    return (
        "Before/after version exchange (both before first reset)  "
        f"pov_valid={before[1]}->{later[1]}  available={before[2]}->{later[2]}\n"
        "This comparison covers only the stored MCU state across the version exchange.\n"
        f"{post_text}"
    )


def comparison(records, *, selected=False, phases=False, allow_observed=False):
    """Pair exactly one early sequence from this boot, never across a restart."""
    if any(row.tag.startswith(V3) for row in records):
        return version_comparison(records, phases=phases, allow_observed=allow_observed)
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


def first_read_timing(startups, records, driver_boot):
    """Use the reporting boot's own PID 1 timing, never the live system's clock."""
    if len(startups) != 1 or not records or not same_instance_in_order(records):
        return None
    source, message = startups[0]
    if not isinstance(source, str) or not re.fullmatch(r"[0-9a-f]{32}", source):
        return None
    if source != driver_boot or not isinstance(message, str):
        return None
    first = records[0]
    if not first.tag.startswith((PRE + "v4 ", V3_PRE + "v4 ")) or any(
        row.tag.startswith((PRE, V3_PRE)) for row in records[1:]
    ):
        return None
    match = STARTUP.fullmatch(message)
    if not match:
        return None
    firmware, loader = map(float, match.groups())
    if not firmware or not loader:
        return None
    linux = first.stamp / 1_000_000
    return (
        f"Estimated time from firmware start to pre-reset record: {firmware + loader + linux:.2f}s "
        f"(firmware {firmware:.3f}s + loader {loader:.3f}s + Linux {linux:.3f}s). "
        "Physical button time unknown."
    )


def report(boot, *, invocation=None, trial=None):
    selected = trial is not None
    ack_trial = selected and trial.slot in (ACK_FLAGS_SLOT, ACK_EARLY_SLOT)
    counters = ack_trial or (selected and trial.slot == COUNTERS_SLOT)
    ack_flags = not selected or ack_trial
    phases = selected and trial.slot != SELECTED_SLOT
    title = f"Boot {boot}"
    driver_filters = ()
    if selected:
        title = f"Selected boot {boot}, fprintd invocation {invocation}"
        if counters:
            title = "Selected boot"
        if phases:
            title += f" ({trial.description})"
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
    startups = []
    driver_boot = None
    state_formats = set()
    unknown_marker = False
    marker_filter = "^mrgf-boot-" if ack_flags else "mrgf-boot-v[123] "
    for event in journal(
        boot,
        f"--grep={marker_filter}|startup fingerprint |presented first frame|"
        "greetd reply to cancel_session: success|^Startup finished in ",
        "_SYSTEMD_UNIT=fprintd.service",
        *driver_filters,
        "+",
        "_COMM=noctalia-greete",
        "+",
        "_PID=1",
        f"MESSAGE_ID={STARTUP_ID}",
    ):
        driver = from_driver(event)
        if selected and (
            event.get("_BOOT_ID") != boot
            or (driver and event.get("_SYSTEMD_INVOCATION_ID") != invocation)
        ):
            continue
        if (
            event.get("_PID") == "1"
            and event.get("_EXE") == "/usr/lib/systemd/systemd"
            and event.get("MESSAGE_ID") == STARTUP_ID
        ):
            startups.append((event.get("_BOOT_ID"), event.get("MESSAGE")))
            continue
        try:
            stamp = int(event["__MONOTONIC_TIMESTAMP"])
        except (KeyError, TypeError, ValueError):
            if selected and not driver:  # Optional greeter timing.
                continue
            raise
        if not 0 <= stamp <= 120_000_000:
            continue
        # Old receipts and the 74 installation gate retain their original schema.
        tag = label(event, counters=counters or not selected, ack_flags=ack_flags)
        if counters and driver and tag and "=v4 " in tag and " procedure=" not in tag:
            print("Expected a POV counters record. Result unknown.")
            return
        if tag is None:
            text = event.get("MESSAGE")
            if not driver:
                continue
            if not isinstance(text, str):
                unknown_marker = True
                continue
            if text.startswith("mrgf-boot-"):
                unknown_marker = True
            phase = next(
                (prefix for prefix in PROBE_PHASES if text.startswith(prefix)), None
            )
            if phase is None:
                # Preserve interruptions in a field check or a gated pre/reset sequence.
                if not (
                    records
                    and text.startswith(BOOT_MARKERS)
                    and (
                        records[-1].tag.startswith(CHECK)
                        or ineligible_version_pre(records[0].tag)
                    )
                ):
                    continue
                phase = "mrgf-boot-"
            # Keep this attempt in sequence without retaining or printing its contents.
            tag = phase + "?"
        # Other phases still participate in the selected invocation's ordering checks.
        elif not selected or not driver or tag.startswith((V3, RESET, POST)):
            # Only the complete exchange below can attribute an observed byte.
            visible = tag.partition(" observed=")[0]
            print(f"{stamp / 1_000_000:8.3f}s  {visible}")
        if tag.startswith("mrgf-boot-"):
            if not records:
                driver_boot = event.get("_BOOT_ID")
            elif driver_boot != event.get("_BOOT_ID"):
                print("Inconsistent driver boot identifiers. Result unknown.")
                return
            if "=v4 " in tag:
                tag, separator, _ = tag.partition(" procedure=")
                state_formats.add(bool(separator))
            pid = event.get("_PID")
            event_invocation = event.get("_SYSTEMD_INVOCATION_ID")
            records.append(Observation(stamp, pid, event_invocation, tag))
    if len(state_formats) > 1:
        print("Inconsistent MCU state formats. Result unknown.")
        return
    timing = first_read_timing(startups, records, driver_boot)
    if timing:
        print(timing)
    if selected or records:
        result = comparison(
            records,
            selected=selected,
            phases=phases,
            allow_observed=ack_flags and state_formats == {True} and not unknown_marker,
        )
        print(result)
    else:
        print("No early MCU status record visible. Result unknown.")


def report_selected(trial):
    name = trial.description
    try:
        receipt = selected_receipt(trial.slot)
    except PermissionError:
        print(
            f"Permission required to read the {name} selection receipt. Result unknown."
        )
        return
    except (OSError, ValueError):
        print(
            f"{name.capitalize()} selection receipt incomplete or invalid. "
            "No reading. Result unknown."
        )
        return
    if receipt is None:
        print(f"No {name} boot selected (trial not installed or slot unused).")
        return
    boot, invocation = receipt
    try:
        report(boot, invocation=invocation, trial=trial)
    except JOURNAL_ERRORS:
        print(
            "Selected trial journal incomplete or unreadable. Result unknown. "
            "Check system journal access and retained boot history."
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--boot", type=int, help="0 for current boot, -1 for previous")
    for flag, slot, name in (
        ("--selected", SELECTED_SLOT, "version trial"),
        ("--selected-phases", PHASES_SLOT, "version-phases trial"),
        ("--selected-retry", RETRY_SLOT, "retry after empty state"),
        ("--selected-counters", COUNTERS_SLOT, "POV counters trial"),
        ("--selected-ack-flags", ACK_FLAGS_SLOT, "ACK flags trial"),
        ("--selected-ack-early", ACK_EARLY_SLOT, "early ACK flags trial"),
    ):
        modes.add_argument(
            flag,
            dest="trial",
            action="store_const",
            const=Trial(slot, name),
            help=f"read the recorded {name}",
        )
    args = parser.parse_args(argv)
    if args.trial:
        report_selected(args.trial)
        return
    boot = args.boot or 0
    if boot > 0:
        parser.error("Use zero or a negative boot offset.")
    try:
        report(boot)
    except JOURNAL_ERRORS:
        raise SystemExit(
            "Boot report unavailable. Check journal access and boot history."
        ) from None


if __name__ == "__main__":
    main()
