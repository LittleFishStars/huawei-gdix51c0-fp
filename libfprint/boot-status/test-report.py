# SPDX-License-Identifier: LGPL-2.1-or-later
"""Exercise all three versions of the report against invented journal entries."""

import io
import json
import os
import runpy
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

script = runpy.run_path(str(Path(__file__).with_name("report.py")))
report = script["report"]
main = script["main"]
BOOT = "01234567-89ab-4cde-8fab-0123456789ab"
BOOT_ID = BOOT.replace("-", "")
INVOCATION = "fedcba9876543210fedcba9876543210"
FIELDS = "pov_count=3 cleared=0 wake_fp=1 wake_ec=0 captures=0"
COUNTERS = " procedure=255 touch_accident=127 up_stop=1 down_stop=2 sensor_timeout=0 master_timeout=3"
CANCEL = "[DBG] [greeter-surface] greetd reply to cancel_session: success"
STARTUP = "Startup finished in 7.987s (firmware) + 8.589s (loader) + 960ms (kernel) + 4.108s (initrd) + 6.651s (userspace) = 28.297s."
PRE = f"mrgf-boot-v2 pre=v4 pov_valid=1 available=2 {FIELDS}"
RESET = "mrgf-boot-v1 stage=before-reset"
POST = f"mrgf-boot-v1 state=v4 pov_valid=0 available=0 {FIELDS}"
WAIT = "mrgf-boot-v1 stage=verify-wait"
CONTACT = "mrgf-boot-v1 stage=contact"
PRE3 = f"mrgf-boot-v3 pre=v4 pov_valid=1 available=3 {FIELDS}"
EMPTY_PRE3 = f"mrgf-boot-v3 pre=v4 pov_valid=0 available=0 {FIELDS}"
CHECK = "mrgf-boot-v3 check="
VERSION = "mrgf-boot-v3 version="
VERSION3 = VERSION + "ok"
AFTER3 = f"mrgf-boot-v3 after-version=v4 pov_valid=1 available=2 {FIELDS}"
ACK_FLAGS = CHECK + "ack-flags"
ACK_INVALID = VERSION + "ack-invalid"
# The 72 boot recorded the failed check and both complete sets of counters.
PRE72 = (
    PRE3.replace("captures=0", "captures=1")
    + " procedure=182 touch_accident=0 up_stop=1 down_stop=1 sensor_timeout=0 master_timeout=0"
)
POST72 = POST + " procedure=0 touch_accident=0 up_stop=0 down_stop=0 sensor_timeout=0 master_timeout=0"
MEASURED_CHECK = ACK_FLAGS + " observed=0xa5"
ACK_SEQUENCE = (PRE72, MEASURED_CHECK, ACK_INVALID, RESET, POST72)
FAILED_EXCHANGE = (
    PRE3.replace("captures=0", "captures=2"),
    "mrgf-boot-v3 version=invalid",
    RESET,
    POST,
)


def row(text, stamp, **extras):
    return {
        "MESSAGE": text,
        "__MONOTONIC_TIMESTAMP": str(stamp),
        "_SYSTEMD_UNIT": "fprintd.service",
        "_EXE": "/usr/lib/fprintd",
        "_PID": "121",
        "_SYSTEMD_INVOCATION_ID": "first",
        **extras,
    }


def render(*rows):
    def journal(boot, *filters):
        if boot == -1:
            return [{"UNIT": "poweroff.target", "JOB_RESULT": "done"}]
        return rows

    output = io.StringIO()
    with patch.dict(report.__globals__, journal=journal), redirect_stdout(output):
        report(0)
    return output.getvalue()


def sequence(*messages):
    return [row(text, stamp) for stamp, text in enumerate(messages, start=1)]


def startup(text=STARTUP, **changes):
    return {
        "MESSAGE": text,
        "MESSAGE_ID": "b07a249cd024414a82dd00cd181378ff",
        "_PID": "1",
        "_EXE": "/usr/lib/systemd/systemd",
        "_BOOT_ID": BOOT_ID,
        "__MONOTONIC_TIMESTAMP": "11720178",
        **changes,
    }


class BootReport(unittest.TestCase):
    def test_cancel_is_a_greeter_event_only(self):
        for exe in (
            "/usr/bin/noctalia-greeter",
            "/opt/noctalia-fingerprint/noctalia-greeter",
        ):
            events = [
                row("startup fingerprint request started", 14_151_097, _EXE=exe),
                row(CANCEL, 22_730_025, _EXE=exe),
                row("greetd: create_session for PRIVATE", 22_773_177, _EXE=exe),
                row(
                    "[INF] [greeter-surface] authentication successful",
                    22_800_589,
                    _EXE=exe,
                ),
            ]
            output = render(*events)
            self.assertIn("22.730s  greeter-session-cancelled", output)
            for text in (
                "PRIVATE",
                "authentication successful",
                "conversation-accepted",
                "conversation-ended",
            ):
                self.assertNotIn(text, output)
            output = render(
                row(CANCEL + " PRIVATE", 1, _EXE=exe),
                row(CANCEL.replace("success", "failure"), 2, _EXE=exe),
                row(CANCEL, 3, _EXE="/tmp/noctalia-greeter"),
                row(CANCEL, 4),
                row(CANCEL, 120_000_001, _EXE=exe),
            )
            self.assertNotIn("cancelled", output)
            self.assertNotIn("PRIVATE", output)

    def test_timing_includes_firmware_and_loader_from_same_boot(self):
        for pre in (PRE, PRE3, EMPTY_PRE3, EMPTY_PRE3 + COUNTERS):
            rows = [row(pre, 14_760_690, _BOOT_ID=BOOT_ID)]
            output = render(startup(), *rows)
            self.assertIn("pre-reset record: 31.34s", output)
            self.assertIn("firmware 7.987s + loader 8.589s + Linux 14.761s", output)
            self.assertIn("Physical button time unknown", output)
            self.assertNotIn(BOOT_ID, output)
            self.assertNotIn(STARTUP, output)
        shorter = STARTUP.replace("7.987s", "7s").replace("4.108s (initrd) + ", "")
        self.assertIn("pre-reset record: 30.35s", render(*rows, startup(shorter)))

    def test_ambiguous_timing_never_supplies_a_button_time(self):
        rows = selected_rows(EMPTY_PRE3, RESET, POST, WAIT)
        for extra in (
            [],
            [startup(), startup()],
            [startup(_BOOT_ID="a" * 32)],
            [startup(_PID="2")],
            [startup(_EXE="/tmp/systemd")],
            [startup(MESSAGE_ID="f" * 32)],
            [startup(_BOOT_ID=None)],
            [startup(STARTUP.replace("7.987s", "0s"))],
            [startup(STARTUP.replace("8.589s", "nan"))],
            [startup(STARTUP + " PRIVATE")],
            [startup([1, 2])],
        ):
            output = render(*extra, *rows)
            self.assertNotIn("Estimated time", output)
            self.assertNotIn("PRIVATE", output)
            self.assertIn("Pre-reset version query skipped", output)
        for bad in (
            [],
            rows[1:],
            [*rows, rows[0]],
            [dict(rows[0], MESSAGE="mrgf-boot-v3 pre=timeout")],
            [rows[0], dict(rows[1], _BOOT_ID="a" * 32)],
            [rows[0], dict(rows[1], _PID="2")],
            [rows[0], dict(rows[1], _SYSTEMD_INVOCATION_ID="other")],
        ):
            self.assertNotIn("Estimated time", render(startup(), *bad))

    def test_cross_boot_records_do_not_supply_a_comparison(self):
        rows = selected_rows(EMPTY_PRE3, RESET, POST)
        for boot in (None, "a" * 32):
            output = render(startup(), rows[0], dict(rows[1], _BOOT_ID=boot), rows[2])
            self.assertIn("Inconsistent driver boot", output)
            self.assertNotIn("query skipped", output)
            self.assertNotIn("Estimated time", output)

    def test_counters_do_not_change_state_comparisons(self):
        for messages, expected in (
            ((EMPTY_PRE3, RESET, POST, WAIT), "Pre-reset version query skipped."),
            ((PRE3, VERSION3, AFTER3, RESET, POST), "available=3->2"),
            ((PRE3, VERSION + "irq-low", RESET, POST), "IRQ was sampled low"),
            ((PRE, RESET, POST), "available=2->0"),
        ):
            extended = [m + COUNTERS if "=v4 " in m else m for m in messages]
            output = render(*sequence(*extended))
            self.assertIn(expected, output)
            self.assertEqual(output.count(COUNTERS), sum("=v4 " in m for m in messages))
            self.assertEqual(output.replace(COUNTERS, ""), render(*sequence(*messages)))
        mixed = render(*sequence(EMPTY_PRE3 + COUNTERS, RESET, POST))
        self.assertIn("Inconsistent MCU state formats", mixed)
        self.assertNotIn("query skipped", mixed)

    def test_extended_state_whitelist_requires_all_six_fields(self):
        for suffix in (
            COUNTERS + " PRIVATE",
            COUNTERS + COUNTERS,
            COUNTERS.replace("=127", "=128"),
            COUNTERS.replace("=255", "=256"),
            COUNTERS.replace("=127", "=007"),
            COUNTERS.replace("=1 ", "=-1 "),
            COUNTERS.replace(" up_stop=1", ""),
            COUNTERS.replace("=3", "=256"),
            COUNTERS.replace("=0 ", "=256 "),
        ):
            output = render(*sequence(EMPTY_PRE3 + suffix, RESET, POST))
            self.assertNotIn("procedure=", output)
            self.assertNotIn("PRIVATE", output)
            self.assertNotIn("query skipped", output)
        for marker in (VERSION3, WAIT, CONTACT, RESET, "mrgf-boot-v3 pre=invalid"):
            self.assertNotIn("procedure=", render(row(marker + COUNTERS, 1)))

    def test_ordered(self):
        pre, reset, post = row(PRE, 10), row(RESET, 11), row(POST, 12)
        greeter = row(
            "startup fingerprint request started PRIVATE",
            10,
            _EXE="/usr/bin/noctalia-greeter",
        )
        output = render(pre, greeter, reset, post, row(WAIT, 13))
        self.assertIn("poweroff requested", output)
        self.assertIn("automatic-request", output)
        self.assertNotIn("PRIVATE", output)
        self.assertIn("pov_valid=1->0  available=2->0", output)
        self.assertNotIn("login", output)

    def test_all_valid_bit_pairs(self):
        for a in "01":
            for b in "01":
                before = PRE.replace("pov_valid=1", f"pov_valid={a}")
                after = POST.replace("pov_valid=0", f"pov_valid={b}")
                output = render(row(before, 1), row(RESET, 2), row(after, 3))
                self.assertIn(f"pov_valid={a}->{b}", output)

    def test_old_boot(self):
        output = render(row(RESET, 1), row(POST, 2), row(WAIT, 3))
        self.assertIn(POST, output)
        self.assertIn("Pre-reset state unknown", output)
        self.assertNotIn("->", output)

    def test_incomplete_or_ambiguous(self):
        pre, reset, post = row(PRE, 10), row(RESET, 11), row(POST, 12)
        for rows in (
            (),
            (pre, post),
            (pre, reset),
            (reset, pre, post),
            (pre, reset, row(POST, 9)),
            (pre, reset, row(POST, 120_000_001)),
            (pre, reset, row(POST, 12, _PID="122")),
            (pre, row(RESET, 11, _PID=None), post),
            (pre, reset, row(POST, 12, _SYSTEMD_INVOCATION_ID="second")),
            tuple(dict(r, _SYSTEMD_INVOCATION_ID=None) for r in (pre, reset, post)),
            (pre, reset, reset, post),
            (pre, reset, post, post),
            (pre, reset, row("mrgf-boot-v1 state=interrupted", 12), post),
        ):
            output = render(*rows)
            self.assertIn("unknown", output)
            self.assertNotIn("->", output)

    def test_errors_never_become_zero(self):
        for reason in (
            "busy",
            "timeout",
            "io",
            "header",
            "skipped",
            "invalid",
            "unsupported version=3",
        ):
            tag = "mrgf-boot-v2 pre=" + reason
            output = render(row(tag, 1), row(RESET, 2), row(POST, 3))
            self.assertIn(tag, output)
            self.assertIn("unknown", output)
            self.assertNotIn("->", output)

    def test_whitelist(self):
        output = render(
            row(PRE + " PRIVATE", 1),
            row(PRE, 2, _EXE="/tmp/fprintd"),
            row(PRE, 3, _SYSTEMD_UNIT="other.service"),
            row(PRE.replace("available=2", "available=16"), 4),
            row(PRE.replace("cleared=0", "cleared=256"), 5),
            row([65, 66], 6),
            row("PRIVATE", 7, _EXE=None),
        )
        self.assertNotIn("PRIVATE", output)
        self.assertNotIn("mrgf-boot", output)
        self.assertIn("unknown", output)

    def test_v3_comparison_and_separate_post(self):
        for bit, available in ((1, 3), (1, 2), (0, 0)):
            with self.subTest(bit=bit, available=available):
                after = f"mrgf-boot-v3 after-version=v4 pov_valid={bit} available={available} {FIELDS}"
                rows = sequence(PRE3, VERSION3, after, RESET, POST, WAIT)
                output = render(*rows)
                self.assertIn(f"pov_valid=1->{bit}  available=3->{available}", output)
                self.assertIn("both before first reset", output)
                self.assertIn(
                    "only the stored MCU state across the version exchange", output
                )
                self.assertIn("Post-reset state  pov_valid=0  available=0", output)
                self.assertNotIn("Before/after reset", output)
                self.assertNotIn("unknown", output)
        rows = sequence(PRE3, VERSION3, AFTER3, RESET, POST, CONTACT, WAIT, WAIT)
        self.assertIn("pov_valid=1->1  available=3->2", render(*rows))

    def test_v3_unknown_post_leaves_pre_reset_comparison_intact(self):
        for tail in (
            (),
            (WAIT,),
            ("mrgf-boot-v1 state=interrupted",),
            ("mrgf-boot-v1 state=invalid",),
            ("mrgf-boot-v1 state=unsupported version=2",),
            ("mrgf-boot-v1 state=PRIVATE",),
        ):
            with self.subTest(tail=tail):
                output = render(*sequence(PRE3, VERSION3, AFTER3, RESET, *tail))
                self.assertIn("pov_valid=1->1  available=3->2", output)
                self.assertIn("Post-reset state unknown", output)
                self.assertNotIn("PRIVATE", output)
                self.assertNotIn("Post-reset state  pov_valid=", output)

    def test_v3_failed_query_reports_only_the_matched_post_reset_reading(self):
        pre, invalid, reset, post = FAILED_EXCHANGE
        for reason, tail in (
            ("invalid", (WAIT,)),
            ("ack-invalid", ()),
            ("irq-low", (WAIT, CONTACT)),
            ("reply-invalid", ()),
        ):
            with self.subTest(reason=reason, tail=tail):
                version = invalid.replace("=invalid", f"={reason}")
                output = render(*sequence(pre, version, reset, post, *tail))
                self.assertIn(version, output)
                self.assertIn("Version query failed.", output)
                self.assertIn(
                    "No after-version recheck was recorded before the first reset.",
                    output,
                )
                self.assertIn("Post-reset state  pov_valid=0  available=0", output)
                self.assertIn("Pre-reset version exchange comparison unknown.", output)
                self.assertNotIn("Before/after", output)
                self.assertNotIn("->", output)

    def test_v3_ambiguous_failed_query_stays_unknown(self):
        pre, invalid, reset, post = FAILED_EXCHANGE
        cases = [
            (reset, *FAILED_EXCHANGE),
            (pre, invalid, AFTER3, reset, post),
            (pre, invalid, reset, WAIT, post),
            (pre, reset, invalid, post),
            (*FAILED_EXCHANGE, VERSION3),
            (*FAILED_EXCHANGE, "mrgf-boot-v3 after-version=PRIVATE"),
            (*FAILED_EXCHANGE, CONTACT),
            (*FAILED_EXCHANGE, WAIT, WAIT),
            (*FAILED_EXCHANGE, CONTACT, WAIT),
            (*FAILED_EXCHANGE, WAIT, CONTACT, CONTACT),
            (pre.replace("available=3", "available=0"), invalid, reset, post),
            (pre, invalid, reset, "mrgf-boot-v1 state=interrupted"),
            (pre, invalid.replace("=invalid", "=busy"), reset, post),
            (pre, invalid.replace("=invalid", "=irq-low PRIVATE"), reset, post),
        ]
        for index, phase in enumerate(FAILED_EXCHANGE):
            head, tail = FAILED_EXCHANGE[:index], FAILED_EXCHANGE[index + 1 :]
            cases.extend([(*head, *tail), (*head, phase, phase, *tail)])
        for messages in cases:
            with self.subTest(messages=messages):
                output = render(*sequence(*messages))
                self.assertIn("Pre-reset version exchange comparison unknown.", output)
                self.assertNotIn("Version query failed.", output)
                self.assertNotIn("Post-reset state  pov_valid=", output)
                self.assertNotIn("->", output)
                self.assertNotIn("PRIVATE", output)

    def test_v3_requires_valid_and_available_first_reading(self):
        for before in (
            PRE3.replace("available=3", "available=0"),
            PRE3.replace("pov_valid=1", "pov_valid=0"),
        ):
            with self.subTest(before=before):
                output = render(*sequence(before, VERSION3, AFTER3, RESET, POST))
                self.assertIn(before, output)
                self.assertIn("unknown", output)
                self.assertNotIn("->", output)

    def test_v3_reports_skipped_version_query_for_an_ineligible_pre_reading(self):
        for valid, available in ((0, 0), (0, 3), (1, 0)):
            before = (
                f"mrgf-boot-v3 pre=v4 pov_valid={valid} available={available} {FIELDS}"
            )
            for tail in ((), (WAIT,), (WAIT, CONTACT)):
                with self.subTest(before=before, tail=tail):
                    output = render(*sequence(before, RESET, POST, *tail))
                    self.assertIn("Pre-reset version query skipped.", output)
                    self.assertIn(
                        f"Pre-reset state  pov_valid={valid}  available={available}",
                        output,
                    )
                    self.assertIn("Post-reset state  pov_valid=0  available=0", output)
                    self.assertNotIn("Version query failed.", output)
                    self.assertNotIn("->", output)
        post = POST.replace("pov_valid=0 available=0", "pov_valid=1 available=2")
        self.assertIn(
            "Post-reset state  pov_valid=1  available=2",
            render(*sequence(EMPTY_PRE3, RESET, post)),
        )

    def test_v3_does_not_infer_a_skip_from_incomplete_or_conflicting_evidence(self):
        for messages in (
            (EMPTY_PRE3, RESET),
            (EMPTY_PRE3, POST, WAIT),
            (RESET, EMPTY_PRE3, POST),
            (EMPTY_PRE3, RESET, "mrgf-boot-v1 state=invalid"),
            (EMPTY_PRE3, RESET, POST, RESET),
            (EMPTY_PRE3, RESET, POST, CONTACT),
            (EMPTY_PRE3, VERSION3, RESET, POST),
            (EMPTY_PRE3, CHECK + "ack-flags", RESET, POST),
            (EMPTY_PRE3, RESET, AFTER3, POST),
            (PRE3, RESET, POST),
            (EMPTY_PRE3, RESET, POST, PRE3),
            (EMPTY_PRE3, PRE, RESET, POST),
            (EMPTY_PRE3, "mrgf-boot-v3 unknown=PRIVATE", RESET, POST),
            (EMPTY_PRE3, RESET, "mrgf-boot-v1 stage=PRIVATE", POST),
            (EMPTY_PRE3, RESET, POST, "mrgf-boot-v2 future=PRIVATE", WAIT),
        ):
            with self.subTest(messages=messages):
                output = render(*sequence(*messages))
                self.assertIn("comparison unknown", output)
                self.assertNotIn("Pre-reset version query skipped.", output)
                self.assertNotIn("Post-reset state  pov_valid=", output)
                self.assertNotIn("PRIVATE", output)

    def test_v3_exact_failure_vocabularies(self):
        phases = [PRE3, VERSION3, AFTER3, RESET, POST]
        state_errors = (
            "skipped",
            "operation",
            "cancelled",
            "io",
            "busy",
            "timeout",
            "header",
            "invalid",
            "unsupported version=255",
        )
        version_errors = (
            "busy",
            "io",
            "timeout",
            "header",
            "invalid",
            "ack-invalid",
            "irq-low",
            "reply-invalid",
            "unsupported",
            "cancelled",
        )
        for index, reasons in (
            (0, state_errors),
            (1, version_errors),
            (2, state_errors),
        ):
            prefix = phases[index].split("=", 1)[0] + "="
            for reason in reasons:
                with self.subTest(index=index, reason=reason):
                    messages = phases.copy()
                    messages[index] = prefix + reason
                    output = render(*sequence(*messages))
                    self.assertIn(messages[index], output)
                    self.assertIn("unknown", output)
                    self.assertNotIn("->", output)

    def test_v3_rejects_missing_phases_prior_reset_retries_and_mixed_versions(self):
        head = (PRE3, VERSION3, AFTER3, RESET)
        cases = [
            (PRE3, VERSION3, AFTER3),
            (PRE3, AFTER3, RESET),
            (VERSION3, AFTER3, RESET),
            (PRE3, VERSION3, RESET, POST),
            (PRE3, AFTER3, VERSION3, RESET),
            (PRE3, VERSION3, RESET, AFTER3),
            (WAIT, *head),
            (RESET, *head),
            (PRE, RESET, POST, *head),
            (PRE, *head),
            (*head, PRE),
            (*head, PRE3),
            (*head, *head),
            (*head, POST, POST),
            (*head, WAIT, POST),
            ("mrgf-boot-v3 pre=operation", *head),
            (*head, "mrgf-boot-v1 state=interrupted", POST),
            (PRE3, VERSION3, "mrgf-boot-v3 version=PRIVATE", AFTER3, RESET),
        ]
        for i, tag in enumerate(head):
            cases.append((*head[:i], tag, *head[i:]))
        for messages in cases:
            with self.subTest(messages=messages):
                output = render(*sequence(*messages))
                self.assertIn("unknown", output)
                self.assertNotIn("->", output)
                self.assertNotIn("PRIVATE", output)

    def test_v3_requires_ordered_timestamps_and_a_single_known_instance(self):
        for phases in (
            (PRE3, VERSION3, AFTER3, RESET, POST),
            (*FAILED_EXCHANGE, WAIT),
            (EMPTY_PRE3, RESET, POST, WAIT),
        ):
            for index in range(len(phases)):
                changes = [
                    {"_PID": "122"},
                    {"_PID": "0"},
                    {"_PID": None},
                    {"_SYSTEMD_INVOCATION_ID": "second"},
                    {"_SYSTEMD_INVOCATION_ID": ""},
                ]
                if index:
                    changes.append({"__MONOTONIC_TIMESTAMP": "0"})
                for change in changes:
                    with self.subTest(phases=phases, index=index, change=change):
                        rows = sequence(*phases)
                        rows[index].update(change)
                        output = render(*rows)
                        self.assertIn("unknown", output)
                        self.assertNotIn("Version query failed.", output)
                        self.assertNotIn("Pre-reset version query skipped.", output)
                        self.assertNotIn("Post-reset state  pov_valid=", output)
                        self.assertNotIn("->", output)

    def test_v3_whitelist_trust_and_window(self):
        for text in (
            PRE3 + " PRIVATE",
            AFTER3.replace("available=2", "available=16"),
            AFTER3.replace("cleared=0", "cleared=256"),
            "mrgf-boot-v3 pre=unsupported",
            "mrgf-boot-v3 pre=unsupported version=256",
            "mrgf-boot-v3 after-version=ok",
            VERSION3 + " RAW",
            "mrgf-boot-v3 version=operation",
            "mrgf-boot-v3 version=unsupported version=4",
            "mrgf-boot-v3 version=skipped",
        ):
            with self.subTest(text=text):
                self.assertNotIn("mrgf-boot-v3", render(row(text, 1)))
        rows = sequence(PRE3, VERSION3, AFTER3, RESET, POST)
        for change in (
            {"_EXE": "/tmp/fprintd"},
            {"_SYSTEMD_UNIT": "other.service"},
            {"__MONOTONIC_TIMESTAMP": "-1"},
            {"__MONOTONIC_TIMESTAMP": "120000001"},
        ):
            with self.subTest(change=change):
                bad_version = dict(rows[1], **change)
                output = render(rows[0], bad_version, *rows[2:])
                self.assertNotIn(VERSION3, output)
                self.assertNotIn("->", output)
        # An unrelated source cannot supply a phase or invalidate a complete sequence.
        untrusted = row("mrgf-boot-v3 version=PRIVATE", 2, _EXE="/tmp/fprintd")
        late_reset = row(RESET, 120_000_001)
        output = render(rows[0], untrusted, *rows[1:], late_reset)
        self.assertIn("pov_valid=1->1  available=3->2", output)
        self.assertNotIn("PRIVATE", output)

    def test_journal_filter_selects_one_boot_and_all_marker_versions(self):
        with patch("subprocess.run") as run, redirect_stdout(io.StringIO()):
            run.return_value.returncode = 0
            run.return_value.stdout = b""
            report(-2)
        previous, current = (call.args[0] for call in run.call_args_list)
        self.assertIn("--boot=-3", previous)
        self.assertIn("--boot=-2", current)
        self.assertIn("_SYSTEMD_UNIT=fprintd.service", current)
        pattern = next(
            arg.removeprefix("--grep=") for arg in current if arg.startswith("--grep=")
        )
        for marker in (RESET, PRE, PRE3, VERSION3, AFTER3, CANCEL, STARTUP):
            self.assertRegex(marker, pattern)


def selected_rows(*messages, boot=BOOT_ID, invocation=INVOCATION):
    return [
        dict(event, _BOOT_ID=boot, _SYSTEMD_INVOCATION_ID=invocation)
        for event in sequence(*messages)
    ]


def journal_result(rows=(), code=0):
    data = b"\n".join(json.dumps(event).encode() for event in rows)
    return subprocess.CompletedProcess([], code, data, b"")


class ReceiptReport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="test-mrgf-report-")
        self.addCleanup(tmp.cleanup)
        self.slot = Path(tmp.name) / "state/slot/used"
        self.phases_slot = Path(tmp.name) / "phases/slot/used"
        self.retry_slot = Path(tmp.name) / "retry/slot/used"
        self.counters_slot = Path(tmp.name) / "counters/slot/used"
        self.ack_flags_slot = Path(tmp.name) / "ack-flags/slot/used"
        self.ack_early_slot = Path(tmp.name) / "ack-early/slot/used"
        self.boot = self.slot / "boot"
        self.invocation = self.slot / "invocation"
        receipt = patch.dict(
            main.__globals__,
            SELECTED_SLOT=self.slot,
            PHASES_SLOT=self.phases_slot,
            RETRY_SLOT=self.retry_slot,
            COUNTERS_SLOT=self.counters_slot,
            ACK_FLAGS_SLOT=self.ack_flags_slot,
            ACK_EARLY_SLOT=self.ack_early_slot,
        )
        receipt.start()
        self.addCleanup(receipt.stop)
        journal = patch("subprocess.run")
        self.run = journal.start()
        self.addCleanup(journal.stop)

    def write_receipt(self, slot=None, *, boot=BOOT, invocation=INVOCATION):
        slot = self.slot if slot is None else slot
        slot.mkdir(parents=True)
        (slot / "boot").write_bytes((boot + "\n").encode())
        (slot / "invocation").write_bytes((invocation + "\n").encode())

    def cli(self, *args):
        with redirect_stdout(io.StringIO()) as output:
            main(list(args))
        return output.getvalue()

    def selected(self, *rows, previous=(), phases=False):
        self.run.side_effect = [journal_result(previous), journal_result(rows)]
        return self.cli("--selected-phases" if phases else "--selected")


class SelectedReport(ReceiptReport):
    def test_selected_command_and_result(self):
        self.write_receipt()
        rows = selected_rows(PRE3, VERSION3, AFTER3, RESET, POST)
        previous = [
            {
                "_PID": "1",
                "_BOOT_ID": "a" * 32,
                "UNIT": "poweroff.target",
                "JOB_RESULT": "done",
            }
        ]
        output = self.selected(*rows, previous=previous)
        self.assertIn(
            f"Selected boot {BOOT_ID}, fprintd invocation {INVOCATION}", output
        )
        self.assertIn("poweroff requested", output)
        self.assertIn("pov_valid=1->1  available=3->2", output)
        self.assertIn("Post-reset state  pov_valid=0  available=0", output)

        common = ["/usr/bin/journalctl", "--no-pager", "--quiet"]
        fields = [
            "--output=json",
            "--output-fields=MESSAGE,_EXE,_SYSTEMD_UNIT,UNIT,JOB_RESULT,_PID,_SYSTEMD_INVOCATION_ID,_BOOT_ID,MESSAGE_ID",
        ]
        previous_cmd, current_cmd = (call.args[0] for call in self.run.call_args_list)
        self.assertEqual(
            previous_cmd,
            [
                *common,
                f"--boot={BOOT_ID}-1",
                *fields,
                "_PID=1",
                "UNIT=poweroff.target",
                "UNIT=reboot.target",
            ],
        )
        self.assertEqual(
            current_cmd,
            [
                *common,
                f"--boot={BOOT_ID}",
                *fields,
                (
                    "--grep=mrgf-boot-v[123] |startup fingerprint |presented first frame|"
                    "greetd reply to cancel_session: success|^Startup finished in "
                ),
                "_SYSTEMD_UNIT=fprintd.service",
                "_EXE=/usr/lib/fprintd",
                f"_SYSTEMD_INVOCATION_ID={INVOCATION}",
                "+",
                "_COMM=noctalia-greete",
                "+",
                "_PID=1",
                "MESSAGE_ID=b07a249cd024414a82dd00cd181378ff",
            ],
        )

    def test_other_boots_and_calls_do_not_supply_or_invalidate_readings(self):
        self.write_receipt()
        rows = selected_rows(PRE3, VERSION3, AFTER3, RESET, POST)
        others = selected_rows(PRE, RESET, POST, PRE3, VERSION3, AFTER3, RESET, POST)
        greeter = dict(
            rows[0],
            MESSAGE="presented first frame PRIVATE",
            _EXE="/usr/bin/noctalia-greeter",
            _SYSTEMD_UNIT="greeter.service",
            _SYSTEMD_INVOCATION_ID="b" * 32,
        )
        undated = greeter.copy()
        del undated["__MONOTONIC_TIMESTAMP"]
        unidentified = greeter.copy()
        del unidentified["_BOOT_ID"]
        output = self.selected(
            *(dict(event, _BOOT_ID="a" * 32) for event in others),
            rows[0],
            *(dict(event, _SYSTEMD_INVOCATION_ID="b" * 32) for event in others),
            greeter,
            undated,
            unidentified,
            dict(greeter, _BOOT_ID="a" * 32),
            *rows[1:],
        )
        self.assertIn("pov_valid=1->1  available=3->2", output)
        for marker in (PRE3, VERSION3, AFTER3, RESET, POST, "greeter-ready"):
            self.assertEqual(output.count(marker), 1)
        self.assertNotIn(PRE, output)
        self.assertNotIn("PRIVATE", output)

    def test_required_phase_must_match_all_four_source_fields(self):
        self.write_receipt()
        for key, wrong in (
            ("_BOOT_ID", "a" * 32),
            ("_SYSTEMD_INVOCATION_ID", "b" * 32),
            ("_EXE", "/tmp/fprintd"),
            ("_SYSTEMD_UNIT", "other.service"),
        ):
            for value in (None, wrong):
                for index in range(4):
                    with self.subTest(key=key, value=value, index=index):
                        rows = selected_rows(PRE3, VERSION3, AFTER3, RESET, POST)
                        if value is None:
                            del rows[index][key]
                        else:
                            rows[index][key] = value
                        output = self.selected(*rows)
                        self.assertNotIn(rows[index]["MESSAGE"], output)
                        self.assertNotIn("->", output)
                        self.assertIn("comparison unknown", output)

    def test_other_invocation_cannot_supply_optional_post(self):
        self.write_receipt()
        rows = selected_rows(PRE3, VERSION3, AFTER3, RESET, POST)
        rows[-1]["_SYSTEMD_INVOCATION_ID"] = "b" * 32
        output = self.selected(*rows)
        self.assertIn("pov_valid=1->1  available=3->2", output)
        self.assertIn("Post-reset state unknown", output)
        self.assertNotIn(POST, output)

    def test_selected_failed_query_requires_its_own_post(self):
        self.write_receipt()
        rows = selected_rows(*FAILED_EXCHANGE, WAIT, CONTACT)
        rows[3]["MESSAGE"] = POST.replace(
            "pov_valid=0 available=0", "pov_valid=1 available=2"
        )
        other_posts = (
            dict(rows[3], _BOOT_ID="a" * 32),
            dict(rows[3], _SYSTEMD_INVOCATION_ID="b" * 32),
        )
        missing = self.selected(*rows[:3], *other_posts, *rows[4:])
        self.assertIn("comparison unknown", missing)
        self.assertNotIn("Version query failed.", missing)
        self.assertNotIn("Post-reset state  pov_valid=", missing)
        output = self.selected(*rows[:3], *other_posts, *rows[3:])
        self.assertIn("Version query failed.", output)
        self.assertIn("Post-reset state  pov_valid=1  available=2", output)
        self.assertIn("comparison unknown", output)
        self.assertNotIn("->", output)
        self.assertNotIn(WAIT, output)
        self.assertNotIn(CONTACT, output)

    def test_selected_requires_v3_even_with_complete_v2(self):
        self.write_receipt()
        for messages in ((), (RESET, POST), (PRE, RESET, POST)):
            with self.subTest(messages=messages):
                output = self.selected(*selected_rows(*messages))
                self.assertIn("No v3 reading", output)
                self.assertNotIn("Before/after reset", output)
                self.assertNotIn("mrgf-boot-v2", output)
                self.assertNotIn("->", output)

    def test_selected_retains_sequence_and_whitelist_checks(self):
        self.write_receipt()
        ordered = (PRE3, VERSION3, AFTER3, RESET, POST)
        for messages in (
            (PRE, *ordered),
            (*ordered, RESET),
            (VERSION3, PRE3, AFTER3, RESET),
            (PRE3, VERSION3 + " PRIVATE", AFTER3, RESET),
            (WAIT, *ordered),
        ):
            with self.subTest(messages=messages):
                output = self.selected(*selected_rows(*messages))
                self.assertIn("comparison unknown", output)
                self.assertNotIn("->", output)
                self.assertNotIn("PRIVATE", output)
                self.assertNotIn("mrgf-boot-v2", output)
        for key in ("_PID", "__MONOTONIC_TIMESTAMP"):
            with self.subTest(missing=key):
                rows = selected_rows(*ordered)
                del rows[1][key]
                output = self.selected(*rows)
                self.assertIn("unknown", output)
                self.assertNotIn("->", output)

    def test_trial_absent_unused_and_partly_written(self):
        self.assertIn("No version trial boot selected", self.cli("--selected"))
        self.slot.parent.mkdir(parents=True)
        self.assertIn("No version trial boot selected", self.cli("--selected"))
        self.slot.mkdir()
        self.assertIn("receipt incomplete or invalid", self.cli("--selected"))
        self.invocation.write_bytes((INVOCATION + "\n").encode())
        self.assertIn("receipt incomplete or invalid", self.cli("--selected"))
        self.invocation.unlink()
        self.boot.write_bytes((BOOT + "\n").encode())
        self.assertIn("receipt incomplete or invalid", self.cli("--selected"))
        self.run.assert_not_called()

    def test_receipt_ids_are_exact_bytes(self):
        self.write_receipt()
        for path, value in (
            (self.boot, BOOT.encode()),
            (self.invocation, INVOCATION.encode()),
        ):
            for bad in (
                b"",
                value[:-1] + b"\n",
                value,
                value.upper() + b"\n",
                value + b"\r\n",
                b" " + value + b"\n",
                value + b"\n\n",
                value + b"\nPRIVATE" * 100,
                b"\xff" + value[1:] + b"\n",
                b"--boot=-1\n",
            ):
                with self.subTest(name=path.name, bad=bad[:39]):
                    path.write_bytes(bad)
                    output = self.cli("--selected")
                    self.assertIn("receipt incomplete or invalid", output)
                    self.assertNotIn("PRIVATE", output)
            path.write_bytes(value + b"\n")
        self.boot.write_bytes((BOOT_ID + "\n").encode())
        self.assertIn("receipt incomplete or invalid", self.cli("--selected"))
        self.run.assert_not_called()

    def test_receipt_requires_regular_files_and_read_access(self):
        self.write_receipt()
        open_file = os.open
        for denied in (self.slot, "boot", "invocation"):
            with self.subTest(denied=denied):

                def restricted_open(name, *args, denied_path=denied, **kwargs):
                    if name == denied_path:
                        raise PermissionError
                    return open_file(name, *args, **kwargs)

                with patch("os.open", restricted_open):
                    self.assertIn("Permission required", self.cli("--selected"))
        alternate = self.slot / "other-boot"
        self.boot.rename(alternate)
        self.boot.symlink_to(alternate)
        self.assertIn("receipt incomplete or invalid", self.cli("--selected"))
        self.boot.unlink()
        self.boot.mkdir()
        self.assertIn("receipt incomplete or invalid", self.cli("--selected"))
        self.run.assert_not_called()

    def test_expired_journal_produces_unknown_without_retry(self):
        self.write_receipt()
        rows = selected_rows(PRE3, VERSION3, AFTER3, RESET, POST)
        self.run.side_effect = [journal_result(code=1), journal_result(rows, code=1)]
        output = self.cli("--selected")
        self.assertIn("previous systemd exit: unknown", output)
        self.assertIn("No v3 reading", output)
        self.assertNotIn("->", output)
        self.assertEqual(self.run.call_count, 2)

    def test_previous_exit_is_independent_of_the_selected_readings(self):
        self.write_receipt()
        rows = selected_rows(PRE3, VERSION3, AFTER3, RESET, POST)
        marker = {
            "_PID": "1",
            "_BOOT_ID": "a" * 32,
            "UNIT": "poweroff.target",
            "JOB_RESULT": "done",
        }
        for previous in (
            journal_result(code=1),
            subprocess.TimeoutExpired([], 12),
            subprocess.CompletedProcess([], 0, b"{partial", b""),
            journal_result([dict(marker, _BOOT_ID=BOOT_ID), dict(marker, _PID="2")]),
            journal_result([marker, dict(marker, UNIT="reboot.target")]),
        ):
            with self.subTest(previous=previous):
                self.run.side_effect = [previous, journal_result(rows)]
                output = self.cli("--selected")
                self.assertIn("previous systemd exit: unknown", output)
                self.assertIn("pov_valid=1->1  available=3->2", output)

    def test_incomplete_or_unreadable_selected_journal_stays_unknown(self):
        self.write_receipt()
        for current in (
            PermissionError(),
            subprocess.TimeoutExpired([], 12),
            subprocess.CompletedProcess([], 0, b"null", b""),
            subprocess.CompletedProcess([], 0, b"{partial PRIVATE", b""),
        ):
            with self.subTest(current=current):
                self.run.side_effect = [journal_result(), current]
                output = self.cli("--selected")
                self.assertIn("incomplete or unreadable. Result unknown", output)
                self.assertNotIn("->", output)
                self.assertNotIn("PRIVATE", output)

    def test_cli_boot_default_offsets_and_mode_conflict(self):
        for args, current, previous in (
            ((), "0", "-1"),
            (("--boot", "-2"), "-2", "-3"),
        ):
            with self.subTest(args=args):
                self.run.reset_mock()
                self.run.return_value = journal_result()
                self.assertIn(f"Boot {current},", self.cli(*args))
                commands = [call.args[0] for call in self.run.call_args_list]
                self.assertEqual(len(commands), 2)
                self.assertIn(f"--boot={previous}", commands[0])
                self.assertIn(f"--boot={current}", commands[1])
        self.run.reset_mock()
        for args in (
            ("--boot", "1"),
            ("--selected", "--boot", "0"),
            ("--selected-phases", "--boot", "0"),
            ("--selected", "--selected-phases"),
            ("--selected-retry", "--selected-phases"),
            ("--selected-retry", "--boot", "0"),
            ("--selected-counters", "--selected-retry"),
            ("--selected-counters", "--boot", "0"),
            ("--selected-ack-flags", "--selected-counters"),
            ("--selected-ack-flags", "--boot", "0"),
            ("--selected-ack-early", "--selected-ack-flags"),
            ("--selected-ack-early", "--boot", "0"),
        ):
            with (
                self.subTest(args=args),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as error,
            ):
                self.cli(*args)
            self.assertEqual(error.exception.code, 2)
        self.run.assert_not_called()


class RetryReport(ReceiptReport):
    def setUp(self):
        super().setUp()
        self.poweroff = {
            "_BOOT_ID": "a" * 32,
            "_PID": "1",
            "UNIT": "poweroff.target",
            "JOB_RESULT": "done",
        }

    def verify(self, rows, exits=None):
        self.run.side_effect = [
            journal_result([self.poweroff] if exits is None else exits),
            journal_result(rows),
        ]
        return script["require_empty_phases_boot"]()

    def test_extra_counters_never_qualify_for_old_receipts(self):
        self.write_receipt(self.phases_slot)
        for pre, post in (
            (EMPTY_PRE3 + COUNTERS, POST),
            (EMPTY_PRE3, POST + COUNTERS),
            (EMPTY_PRE3 + COUNTERS, POST + COUNTERS),
        ):
            rows = selected_rows(pre, RESET, post, WAIT)
            with self.assertRaises(ValueError):
                self.verify(rows)
            output = self.selected(*rows, phases=True)
            self.assertNotIn("procedure=", output)
            self.assertNotIn("query skipped", output)

    def test_selected_timing_and_cancellation_ignore_foreign_boot(self):
        self.write_receipt(self.phases_slot)
        rows = selected_rows(EMPTY_PRE3, RESET, POST, WAIT)
        cancel = row(
            CANCEL, 22_730_025, _EXE="/usr/bin/noctalia-greeter", _BOOT_ID=BOOT_ID
        )
        output = self.selected(
            startup(), *rows, cancel, dict(cancel, _BOOT_ID="b" * 32), phases=True
        )
        self.assertEqual(output.count("greeter-session-cancelled"), 1)
        self.assertIn("pre-reset record: 16.58s", output)
        self.assertIn("Pre-reset version query skipped", output)
        self.assertNotIn(
            "Estimated time",
            self.selected(startup(_BOOT_ID="a" * 32), *rows, phases=True),
        )

    def test_requires_the_phases_receipt_and_two_real_zero_readings(self):
        self.write_receipt()
        with self.assertRaises(ValueError):
            self.verify(selected_rows(EMPTY_PRE3, RESET, POST))
        self.run.assert_not_called()
        self.write_receipt(self.phases_slot)
        for tail in ((), (WAIT,), (WAIT, CONTACT)):
            self.assertEqual(
                self.verify(selected_rows(EMPTY_PRE3, RESET, POST, *tail)),
                (BOOT_ID, INVOCATION),
            )
        prev, current = self.run.call_args_list[-2:]
        self.assertIn(f"--boot={BOOT_ID}-1", prev.args[0])
        pattern = next(
            a.removeprefix("--grep=")
            for a in current.args[0]
            if a.startswith("--grep=")
        )
        self.assertRegex("mrgf-boot-v4 unexpected", pattern)
        for option in (
            f"--boot={BOOT_ID}",
            f"_SYSTEMD_INVOCATION_ID={INVOCATION}",
            "_SYSTEMD_UNIT=fprintd.service",
            "_EXE=/usr/lib/fprintd",
        ):
            self.assertIn(option, current.args[0])
        for messages in (
            (),
            (EMPTY_PRE3, RESET),
            (EMPTY_PRE3, RESET, POST, RESET),
            (EMPTY_PRE3, RESET, POST, CONTACT),
            (PRE3, RESET, POST),
            (EMPTY_PRE3.replace("available=0", "available=2"), RESET, POST),
            (EMPTY_PRE3, RESET, POST.replace("pov_valid=0", "pov_valid=1")),
            (EMPTY_PRE3, VERSION + "irq-low", RESET, POST),
            (EMPTY_PRE3, "mrgf-boot-v3 future=PRIVATE", RESET, POST),
            (EMPTY_PRE3, "mrgf-boot-v4 unexpected", RESET, POST),
        ):
            with self.subTest(messages=messages), self.assertRaises(ValueError):
                self.verify(selected_rows(*messages))

    def test_snapshot_queries_share_files_and_never_fall_back_to_live_history(self):
        self.write_receipt(self.phases_slot)
        files = [
            self.slot.parent / name for name in ("system.journal", "system@abc.journal")
        ]
        rows = selected_rows(EMPTY_PRE3, RESET, POST)
        gate = script["require_empty_phases_boot"]
        self.run.side_effect = [journal_result([self.poweroff]), journal_result(rows)]
        self.assertEqual(gate(journal_files=files), (BOOT_ID, INVOCATION))
        self.assertEqual(self.run.call_count, 2)
        for call in self.run.call_args_list:
            self.assertEqual(
                [a for a in call.args[0] if a.startswith("--file=")],
                [f"--file={p}" for p in files],
            )
        self.run.reset_mock()
        self.run.side_effect = [journal_result([self.poweroff]), journal_result(code=1)]
        with self.assertRaises(ValueError):
            gate(journal_files=files)
        self.assertEqual(self.run.call_count, 2)

    def test_foreign_or_incomplete_driver_evidence_and_conflicting_exits(self):
        self.write_receipt(self.phases_slot)
        rows = selected_rows(EMPTY_PRE3, RESET, POST, WAIT)
        for field, value in (
            ("_BOOT_ID", "b" * 32),
            ("_SYSTEMD_INVOCATION_ID", "b" * 32),
            ("_EXE", "/other"),
            ("_SYSTEMD_UNIT", "other.service"),
            ("_PID", "3"),
            ("__MONOTONIC_TIMESTAMP", "0"),
            ("__MONOTONIC_TIMESTAMP", "120000001"),
            ("__MONOTONIC_TIMESTAMP", None),
        ):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                self.verify([rows[0], dict(rows[1], **{field: value}), *rows[2:]])
        for exits in (
            [],
            [self.poweroff] * 2,
            [self.poweroff, dict(self.poweroff, UNIT="reboot.target")],
            [dict(self.poweroff, _PID="2")],
            [dict(self.poweroff, _BOOT_ID=BOOT_ID)],
            [dict(self.poweroff, JOB_RESULT="failed")],
        ):
            with self.subTest(exits=exits), self.assertRaises(ValueError):
                self.verify(rows, exits)
        for failed in (
            journal_result(rows, code=1),
            PermissionError(),
            subprocess.TimeoutExpired([], 12),
        ):
            self.run.side_effect = [journal_result([self.poweroff]), failed]
            with self.assertRaises(ValueError):
                script["require_empty_phases_boot"]()

    def test_retry_report_uses_only_its_own_receipt_and_phase_checks(self):
        self.write_receipt(self.phases_slot, invocation="b" * 32)
        self.assertIn("No retry", self.cli("--selected-retry"))
        self.run.assert_not_called()
        self.write_receipt(self.retry_slot)
        other = selected_rows(EMPTY_PRE3, RESET, POST, invocation="b" * 32)
        rows = selected_rows(
            PRE3, CHECK + "ack-echo", VERSION + "ack-invalid", RESET, POST
        )
        self.run.side_effect = [journal_result(), journal_result(other + rows)]
        text = self.cli("--selected-retry")
        self.assertIn("retry after empty state", text)
        self.assertIn("did not echo", text)
        self.assertNotIn(EMPTY_PRE3, text)
        self.run.side_effect = [
            journal_result(),
            journal_result(selected_rows(*FAILED_EXCHANGE)),
        ]
        self.assertIn("Legacy v3", self.cli("--selected-retry"))


class CountersReport(ReceiptReport):
    def test_counters_receipt_uses_one_invocation_and_hides_receipt_ids(self):
        self.assertEqual(
            script["COUNTERS_SLOT"], "/var/lib/mrgf-fp-pov-counters/slot/used"
        )
        self.write_receipt(self.retry_slot, invocation="b" * 32)
        self.assertIn("No POV counters", self.cli("--selected-counters"))
        self.run.assert_not_called()
        self.write_receipt(self.counters_slot)
        other = selected_rows(*FAILED_EXCHANGE, invocation="b" * 32)
        rows = selected_rows(EMPTY_PRE3 + COUNTERS, RESET, POST + COUNTERS, WAIT)
        self.run.side_effect = [
            journal_result(),
            journal_result([startup(), *other, *rows]),
        ]
        text = self.cli("--selected-counters")
        self.assertEqual(text.count(COUNTERS), 2)
        self.assertIn("query skipped", text)
        self.assertIn("Estimated time", text)
        for value in (BOOT_ID, INVOCATION, "version=invalid"):
            self.assertNotIn(value, text)
        query = self.run.call_args.args[0]
        self.assertIn(f"--boot={BOOT_ID}", query)
        self.assertIn(f"_SYSTEMD_INVOCATION_ID={INVOCATION}", query)

    def test_selected_modes_never_substitute_one_anothers_state_format(self):
        for slot in (self.slot, self.phases_slot, self.retry_slot, self.counters_slot):
            self.write_receipt(slot)
        for flag in ("--selected", "--selected-phases", "--selected-retry"):
            rows = selected_rows(EMPTY_PRE3 + COUNTERS, RESET, POST + COUNTERS)
            self.run.side_effect = [journal_result(), journal_result(rows)]
            output = self.cli(flag)
            self.assertNotIn("query skipped", output)
            self.assertNotIn("procedure=", output)
        for pre, post in (
            (EMPTY_PRE3, POST),
            (EMPTY_PRE3 + COUNTERS, POST),
            (EMPTY_PRE3, POST + COUNTERS),
        ):
            self.run.side_effect = [
                journal_result(),
                journal_result(selected_rows(pre, RESET, post)),
            ]
            output = self.cli("--selected-counters")
            self.assertIn("Result unknown", output)
            self.assertNotIn("query skipped", output)

    def test_counters_report_preserves_valid_and_failed_version_exchanges(self):
        self.write_receipt(self.counters_slot)
        for version, expected in (
            ((VERSION3, AFTER3 + COUNTERS), "available=3->2"),
            ((CHECK + "ack-echo", VERSION + "ack-invalid"), "did not echo"),
            ((VERSION + "irq-low",), "IRQ was sampled low"),
        ):
            rows = selected_rows(PRE3 + COUNTERS, *version, RESET, POST + COUNTERS)
            self.run.side_effect = [journal_result(), journal_result(rows)]
            self.assertIn(expected, self.cli("--selected-counters"))


class AckFlagsReport(ReceiptReport):
    def replay(self, rows, *args):
        self.run.side_effect = [journal_result(), journal_result(rows)]
        return self.cli(*args)

    def assert_no_observed_byte(self, output):
        self.assertNotIn("observed=", output)
        self.assertNotIn("observed ACK flags were", output)
        self.assertNotIn("0xa5", output)
        self.assertNotIn("PRIVATE", output)

    def test_early_receipt_is_independent_and_uses_its_own_timing(self):
        self.assertEqual(script["ACK_EARLY_SLOT"], "/var/lib/mrgf-fp-ack-early/slot/used")
        self.write_receipt(self.ack_early_slot)
        self.assertIn("No ACK flags trial boot selected", self.cli("--selected-ack-flags"))
        self.run.assert_not_called()
        old_boot = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        old_invocation = "b" * 32
        self.write_receipt(self.ack_flags_slot, boot=old_boot, invocation=old_invocation)
        foreign = selected_rows(
            *ACK_SEQUENCE, boot=old_boot.replace("-", ""), invocation=old_invocation
        )
        rows = selected_rows(EMPTY_PRE3 + COUNTERS, RESET, POST72, WAIT)
        for index, event in enumerate(rows):
            event["__MONOTONIC_TIMESTAMP"] = str(2_000_000 + index)
        output = self.replay([startup(), *foreign, *rows], "--selected-ack-early")
        query = self.run.call_args.args[0]
        self.assertIn(f"--boot={BOOT_ID}", query)
        self.assertIn(f"_SYSTEMD_INVOCATION_ID={INVOCATION}", query)
        self.assertIn("Selected boot (early ACK flags trial)", output)
        self.assertIn("Pre-reset version query skipped.", output)
        self.assertIn("Pre-reset state  pov_valid=0  available=0", output)
        self.assertIn("Post-reset state  pov_valid=0  available=0", output)
        self.assertIn("pre-reset record: 18.58s", output)
        self.assertIn("firmware 7.987s + loader 8.589s + Linux 2.000s", output)
        self.assertIn("Physical button time unknown.", output)
        self.assert_no_observed_byte(output)
        for value in (BOOT_ID, INVOCATION, old_boot.replace("-", ""), old_invocation, "ack-flags"):
            self.assertNotIn(value, output)

    def test_early_ack_report_matches_71_for_complete_and_ambiguous_records(self):
        self.write_receipt(self.ack_flags_slot)
        self.assertIn("No early ACK flags trial boot selected", self.cli("--selected-ack-early"))
        self.run.assert_not_called()
        self.write_receipt(self.ack_early_slot)
        for messages, expected in (
            (ACK_SEQUENCE, "The observed ACK flags were 0xa5 (expected 0x07)."),
            ((PRE72, ACK_FLAGS, ACK_INVALID, RESET, POST72), "The ACK flags differed"),
            ((PRE3, MEASURED_CHECK, ACK_INVALID, RESET, POST72), "Expected a POV counters record"),
        ):
            rows = selected_rows(*messages, WAIT)
            original = self.replay(rows, "--selected-ack-flags")
            early = self.replay(rows, "--selected-ack-early")
            self.assertIn(expected, early)
            self.assertEqual(
                early, original.replace("(ACK flags trial)", "(early ACK flags trial)")
            )

    def test_independent_receipt_and_confirmed_byte_in_timestamp_order(self):
        self.assertEqual(script["ACK_FLAGS_SLOT"], "/var/lib/mrgf-fp-ack-flags/slot/used")
        self.write_receipt(self.counters_slot)
        self.assertIn("No ACK flags trial boot selected", self.cli("--selected-ack-flags"))
        self.run.assert_not_called()
        self.write_receipt(self.ack_flags_slot)
        rows = selected_rows(*ACK_SEQUENCE, WAIT, CONTACT)
        foreign = selected_rows(ACK_FLAGS + " observed=0x01", invocation="b" * 32)
        output = self.replay([rows[0], *foreign, *rows[1:]], "--selected-ack-flags")
        query = self.run.call_args.args[0]
        self.assertIn(f"--boot={BOOT_ID}", query)
        self.assertIn(f"_SYSTEMD_INVOCATION_ID={INVOCATION}", query)
        pattern = next(
            arg.removeprefix("--grep=") for arg in query if arg.startswith("--grep=")
        )
        self.assertRegex("mrgf-boot-v4 future=PRIVATE", pattern)
        for text in (BOOT_ID, INVOCATION, "0x01"):
            self.assertNotIn(text, output)
        for text in (output, self.replay(rows, "--boot", "0")):
            self.assertIn("The observed ACK flags were 0xa5 (expected 0x07).", text)
            self.assertEqual(text.count("0xa5"), 1)
            self.assertNotIn("observed=", text)
            self.assertIn("Post-reset state  pov_valid=0  available=0", text)
            self.assertIn("Pre-reset version exchange comparison unknown.", text)
            order = (PRE72, ACK_FLAGS, ACK_INVALID, RESET, POST72)
            indices = [text.index(marker) for marker in order]
            self.assertEqual(indices, sorted(indices))
            self.assertNotIn("->", text)

    def test_current_72_record_keeps_its_original_diagnosis(self):
        self.write_receipt(self.counters_slot)
        self.write_receipt(self.ack_flags_slot)
        rows = selected_rows(PRE72, ACK_FLAGS, ACK_INVALID, RESET, POST72, WAIT)
        for args in (("--boot", "0"), ("--selected-counters",), ("--selected-ack-flags",)):
            with self.subTest(args=args):
                output = self.replay(rows, *args)
                for marker in (PRE72, ACK_FLAGS, ACK_INVALID, POST72):
                    self.assertIn(marker, output)
                self.assertIn(
                    "Version query failed. The ACK flags differed from the expected value.", output
                )
                self.assertIn("Post-reset state  pov_valid=0  available=0", output)
                self.assert_no_observed_byte(output)

    def test_old_receipts_do_not_accept_an_observed_byte(self):
        for slot, flag, before, after in (
            (self.slot, "--selected", PRE3, POST),
            (self.phases_slot, "--selected-phases", PRE3, POST),
            (self.retry_slot, "--selected-retry", PRE3, POST),
            (self.counters_slot, "--selected-counters", PRE72, POST72),
        ):
            with self.subTest(flag=flag):
                self.write_receipt(slot)
                rows = selected_rows(before, MEASURED_CHECK, ACK_INVALID, RESET, after)
                output = self.replay(rows, flag)
                self.assert_no_observed_byte(output)
                self.assertIn("comparison unknown", output)
                self.assertNotIn("Version query failed.", output)

    def test_exact_byte_whitelist(self):
        for value in range(256):
            with self.subTest(value=value):
                byte = f"0x{value:02x}"
                check = ACK_FLAGS + " observed=" + byte
                output = render(*selected_rows(PRE72, check, ACK_INVALID, RESET, POST72))
                if value == 7:
                    self.assert_no_observed_byte(output)
                else:
                    self.assertIn(ACK_FLAGS, output)
                    self.assertEqual(output.count(byte), 1)
                    self.assertIn(f"The observed ACK flags were {byte} (expected 0x07).", output)
        self.write_receipt(self.ack_flags_slot)
        for invalid in (
            "", "1", "a5", "0xa", "0x0a5", "0X01", "0xAf", "0x０１", "0x01\n",
            "00x01", "0x03 PRIVATE", "0x01 observed=0x02", " 0x02",
        ):
            with self.subTest(invalid=invalid):
                check = ACK_FLAGS + " observed=" + invalid
                rows = selected_rows(PRE72, check, ACK_INVALID, RESET, POST72)
                self.assert_no_observed_byte(self.replay(rows, "--selected-ack-flags"))
        for check in (CHECK + "ack-echo observed=0xa5", CHECK + "observed=0xa5 ack-flags"):
            rows = selected_rows(PRE72, check, ACK_INVALID, RESET, POST72)
            self.assert_no_observed_byte(self.replay(rows, "--selected-ack-flags"))

    def test_observed_check_requires_one_complete_eligible_exchange(self):
        self.write_receipt(self.ack_flags_slot)
        cases = []
        for i, marker in enumerate(ACK_SEQUENCE):
            before, after = ACK_SEQUENCE[:i], ACK_SEQUENCE[i + 1 :]
            cases.extend([(*before, *after), (*before, marker, marker, *after)])
        for pre, post in (
            (EMPTY_PRE3 + COUNTERS, POST72),
            (PRE72.replace("available=3", "available=0"), POST72),
            (PRE72.replace("pov_valid=1", "pov_valid=0"), POST72),
            (PRE3, POST), (PRE3, POST72), (PRE72, POST),
            (PRE72.replace(" up_stop=1", ""), POST72),
            (PRE72, POST72 + " extra=PRIVATE"),
            (PRE72, "mrgf-boot-v1 state=interrupted"),
        ):
            cases.append((pre, MEASURED_CHECK, ACK_INVALID, RESET, post))
        for reason in ("ok", "reply-invalid", "irq-low", "invalid"):
            cases.append((PRE72, MEASURED_CHECK, VERSION + reason, RESET, POST72))
        cases.extend([
            (PRE72, ACK_INVALID, MEASURED_CHECK, RESET, POST72),
            (PRE72, MEASURED_CHECK, ACK_INVALID, AFTER3 + COUNTERS, RESET, POST72),
            (PRE72, MEASURED_CHECK, CHECK + "ack-echo", ACK_INVALID, RESET, POST72),
            (*ACK_SEQUENCE, CONTACT, WAIT),
        ])
        for i in range(len(ACK_SEQUENCE) + 1):
            for unknown in ("mrgf-boot-v3 unexpected=PRIVATE", "mrgf-boot-v4 future=PRIVATE", [255]):
                cases.append((*ACK_SEQUENCE[:i], unknown, *ACK_SEQUENCE[i:]))
        for messages in cases:
            with self.subTest(messages=messages):
                rows = selected_rows(*messages)
                self.assert_no_observed_byte(self.replay(rows, "--selected-ack-flags"))
                self.assert_no_observed_byte(self.replay(rows, "--boot", "0"))

    def test_observed_check_requires_its_own_process_and_invocation(self):
        self.write_receipt(self.ack_flags_slot)
        self.write_receipt(self.ack_early_slot)
        for index in range(len(ACK_SEQUENCE)):
            for changes in (
                {"_BOOT_ID": "b" * 32}, {"_PID": "122"}, {"_PID": None},
                {"_SYSTEMD_INVOCATION_ID": "b" * 32}, {"_SYSTEMD_INVOCATION_ID": None},
                {"_EXE": "/tmp/fprintd"}, {"_SYSTEMD_UNIT": "other.service"},
                {"__MONOTONIC_TIMESTAMP": "6" if index == 0 else "0"},
                {"__MONOTONIC_TIMESTAMP": "120000001"},
            ):
                with self.subTest(index=index, changes=changes):
                    rows = selected_rows(*ACK_SEQUENCE)
                    rows[index].update(changes)
                    self.assert_no_observed_byte(self.replay(rows, "--selected-ack-flags"))
                    self.assert_no_observed_byte(self.replay(rows, "--selected-ack-early"))
                    self.assert_no_observed_byte(self.replay(rows, "--boot", "0"))

    def test_other_complete_71_outcomes_keep_their_meaning(self):
        self.write_receipt(self.ack_flags_slot)
        for messages, expected in (
            ((EMPTY_PRE3 + COUNTERS, RESET, POST72), "Pre-reset version query skipped."),
            ((PRE72, VERSION3, AFTER3 + COUNTERS, RESET, POST72), "available=3->2"),
            ((PRE72, CHECK + "ack-echo", ACK_INVALID, RESET, POST72), "did not echo"),
            ((PRE72, VERSION + "irq-low", RESET, POST72), "IRQ was sampled low"),
        ):
            with self.subTest(messages=messages):
                output = self.replay(selected_rows(*messages), "--selected-ack-flags")
                self.assertIn(expected, output)
                self.assert_no_observed_byte(output)

    def test_truncated_or_conflicting_version_ok_stays_unknown(self):
        self.write_receipt(self.ack_flags_slot)
        for messages in (
            (PRE72, VERSION3),
            (PRE72, VERSION3, AFTER3 + COUNTERS),
            (PRE72, MEASURED_CHECK, VERSION3),
            (PRE72, MEASURED_CHECK, VERSION3, RESET),
            (PRE72, MEASURED_CHECK, VERSION3 + " PRIVATE", RESET, POST72),
            (PRE72, MEASURED_CHECK, VERSION3, AFTER3 + COUNTERS, RESET, POST72),
        ):
            with self.subTest(messages=messages):
                rows = selected_rows(*messages)
                for args in (("--boot", "0"), ("--selected-ack-flags",)):
                    output = self.replay(rows, *args)
                    self.assertIn("comparison unknown", output)
                    self.assert_no_observed_byte(output)
                    self.assertNotIn("->", output)


class PhasesReport(ReceiptReport):
    def test_skipped_version_query_requires_the_selected_boot_and_invocation(self):
        self.write_receipt(self.phases_slot)
        rows = selected_rows(EMPTY_PRE3, RESET, POST, WAIT)
        self.assertIn(
            "Pre-reset version query skipped.", self.selected(*rows, phases=True)
        )
        for field, value in (
            ("_BOOT_ID", "a" * 32),
            ("_SYSTEMD_INVOCATION_ID", "b" * 32),
            ("_SYSTEMD_UNIT", "other.service"),
            ("_EXE", "/other/fprintd"),
        ):
            for index in range(3):
                with self.subTest(field=field, index=index):
                    mixed = rows.copy()
                    mixed[index] = dict(mixed[index], **{field: value})
                    output = self.selected(*mixed, phases=True)
                    self.assertNotIn("Pre-reset version query skipped.", output)
                    self.assertNotIn("Post-reset state  pov_valid=", output)

    def test_separate_receipts_select_their_own_boot_and_invocation(self):
        self.assertEqual(
            script["SELECTED_SLOT"], "/var/lib/mrgf-fp-version-trial/slot/used"
        )
        self.assertEqual(
            script["PHASES_SLOT"], "/var/lib/mrgf-fp-version-phases/slot/used"
        )
        old_boot = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        old_invocation = "b" * 32
        self.write_receipt(boot=old_boot, invocation=old_invocation)
        self.write_receipt(self.phases_slot)
        old = selected_rows(
            *FAILED_EXCHANGE, boot=old_boot.replace("-", ""), invocation=old_invocation
        )
        current = selected_rows(PRE3, VERSION + "irq-low", RESET, POST)
        legacy = self.selected(*current, *old)
        self.assertIn(VERSION + "invalid", legacy)
        self.assertIn("Version query failed.", legacy)
        self.assertNotIn("irq-low", legacy)
        phases = self.selected(*old, *current, phases=True)
        self.assertIn(VERSION + "irq-low", phases)
        self.assertNotIn(VERSION + "invalid", phases)
        self.assertIn("Version query failed.", phases)
        previous, selected = (call.args[0] for call in self.run.call_args_list[-2:])
        self.assertIn(f"--boot={BOOT_ID}-1", previous)
        self.assertIn(f"--boot={BOOT_ID}", selected)
        self.assertIn(f"_SYSTEMD_INVOCATION_ID={INVOCATION}", selected)

    def test_absent_incomplete_or_inaccessible_phases_receipt_stops_before_journal(
        self,
    ):
        self.write_receipt()
        flag = "--selected-phases"
        self.assertIn("No version-phases trial boot selected", self.cli(flag))
        self.phases_slot.mkdir(parents=True)
        (self.phases_slot / "boot").write_bytes((BOOT + "\n").encode())
        self.assertIn("receipt incomplete or invalid", self.cli(flag))
        (self.phases_slot / "invocation").write_bytes(b"PRIVATE\n")
        output = self.cli(flag)
        self.assertIn("receipt incomplete or invalid", output)
        self.assertNotIn("PRIVATE", output)
        with patch("os.open", side_effect=PermissionError) as denied:
            self.assertIn("Permission required", self.cli(flag))
            self.assertEqual(
                [c.args[0] for c in denied.call_args_list], [self.phases_slot]
            )
        self.run.assert_not_called()

    def test_no_selected_v3_reading_or_journal_access(self):
        self.write_receipt(self.phases_slot)
        self.assertIn("No version trial boot selected", self.cli("--selected"))
        self.run.assert_not_called()
        for rows in (
            [],
            selected_rows(PRE, RESET, POST),
            selected_rows(PRE3, invocation="c" * 32),
        ):
            with self.subTest(rows=rows):
                output = self.selected(*rows, phases=True)
                self.assertIn("No v3 reading", output)
                self.assertIn("Result unknown", output)
                self.assertNotIn("Version query failed.", output)
        self.run.reset_mock()
        self.run.side_effect = [journal_result(), PermissionError()]
        self.assertIn(
            "incomplete or unreadable. Result unknown", self.cli("--selected-phases")
        )
        self.assertEqual(self.run.call_count, 2)

    def test_legacy_invalid_is_incompatible_with_the_phases_receipt(self):
        self.write_receipt(self.phases_slot)
        for messages in (
            FAILED_EXCHANGE,
            (VERSION + "invalid",),
            (PRE3, VERSION3, AFTER3, RESET, POST, VERSION + "invalid"),
            (PRE3, CHECK + "ack-command", VERSION + "invalid", RESET, POST),
        ):
            with self.subTest(messages=messages):
                output = self.selected(*selected_rows(*messages), phases=True)
                self.assertIn("Legacy v3 version=invalid", output)
                self.assertIn("version-phases trial is unsupported", output)
                self.assertIn("comparison unknown", output)
                self.assertNotIn("Version query failed.", output)
                self.assertNotIn("Post-reset state  pov_valid=", output)
                self.assertNotIn("->", output)

    def test_ok_and_shared_errors_use_the_original_v3_rules(self):
        self.write_receipt(self.phases_slot)
        output = self.selected(
            *selected_rows(PRE3, VERSION3, AFTER3, RESET, POST), phases=True
        )
        self.assertIn("pov_valid=1->1  available=3->2", output)
        self.assertIn("Post-reset state  pov_valid=0  available=0", output)
        for reason in ("busy", "io", "timeout", "header", "unsupported", "cancelled"):
            with self.subTest(reason=reason):
                rows = selected_rows(PRE3, VERSION + reason, RESET, POST)
                output = self.selected(*rows, phases=True)
                self.assertIn(VERSION + reason, output)
                self.assertIn("comparison unknown", output)
                self.assertNotIn("Version query failed.", output)
                self.assertNotIn("Legacy v3", output)
        rows = selected_rows(
            PRE3, VERSION3, "mrgf-boot-v3 after-version=invalid", RESET
        )
        output = self.selected(*rows, phases=True)
        self.assertIn("comparison unknown", output)
        self.assertNotIn("Legacy v3", output)

    def test_coarse_reasons_without_a_check_keep_the_post_reset_reading(self):
        self.write_receipt(self.phases_slot)
        for reason, detail in (
            ("ack-invalid", "six-byte ACK failed inner decoding or a field check"),
            ("irq-low", "IRQ was sampled low after a valid ACK"),
            (
                "reply-invalid",
                "version reply failed inner decoding or a command or length check",
            ),
        ):
            with self.subTest(reason=reason):
                rows = selected_rows(PRE3, VERSION + reason, RESET, POST, WAIT, CONTACT)
                output = self.selected(*rows, phases=True)
                self.assertIn(detail, output)
                self.assertIn(
                    "No after-version recheck was recorded before the first reset.",
                    output,
                )
                self.assertIn("Post-reset state  pov_valid=0  available=0", output)
                self.assertIn("comparison unknown", output)
                self.assertNotIn(CHECK, output)
                self.assertNotIn("->", output)

    def test_each_check_explains_its_own_failure(self):
        self.write_receipt(self.phases_slot)
        for phase, check, detail in (
            ("ack-invalid", "ack-length", "ACK inner length check failed"),
            ("ack-invalid", "ack-checksum", "ACK checksum did not match"),
            ("ack-invalid", "ack-command", "ACK command code was unexpected"),
            ("ack-invalid", "ack-echo", "ACK did not echo the version command"),
            ("ack-invalid", "ack-flags", "ACK flags differed"),
            (
                "reply-invalid",
                "reply-length",
                "version reply inner length check failed",
            ),
            ("reply-invalid", "reply-checksum", "version reply checksum did not match"),
            (
                "reply-invalid",
                "reply-command",
                "version reply carried an unexpected command",
            ),
        ):
            with self.subTest(phase=phase, check=check):
                rows = selected_rows(PRE3, CHECK + check, VERSION + phase, RESET, POST)
                output = self.selected(*rows, phases=True)
                self.assertIn(CHECK + check, output)
                self.assertIn(VERSION + phase, output)
                self.assertIn(detail, output)
                self.assertIn("Version query failed.", output)
                self.assertIn("Post-reset state  pov_valid=0  available=0", output)
                self.assertIn("comparison unknown", output)
                self.assertNotIn("->", output)

    def test_conflicting_duplicate_missing_or_out_of_order_checks_stay_unknown(self):
        self.write_receipt(self.phases_slot)
        check = CHECK + "ack-checksum"
        failure = VERSION + "ack-invalid"
        for middle in (
            (check, VERSION + "reply-invalid"),
            (CHECK + "reply-length", failure),
            (check, VERSION + "irq-low"),
            (check, VERSION3, AFTER3),
            (check, VERSION + "timeout"),
            (check,),
            (failure, check),
            (check, WAIT, failure),
            (check, check, failure),
            (check, failure, failure),
            (check, failure, check),
            (CHECK + "ack-checksum PRIVATE", failure),
        ):
            with self.subTest(middle=middle):
                rows = selected_rows(PRE3, *middle, RESET, POST)
                output = self.selected(*rows, phases=True)
                self.assertIn("comparison unknown", output)
                self.assertNotIn("Version query failed.", output)
                self.assertNotIn("checksum did not match", output)
                self.assertNotIn("Post-reset state  pov_valid=", output)
                self.assertNotIn("PRIVATE", output)

    def test_unrecognized_driver_markers_interrupt_check_pairing(self):
        self.write_receipt(self.phases_slot)
        for marker_version in (1, 2, 3):
            with self.subTest(marker_version=marker_version):
                pre, check, unknown, coarse, reset, post = selected_rows(
                    PRE3,
                    CHECK + "ack-flags",
                    f"mrgf-boot-v{marker_version} unknown=PRIVATE",
                    VERSION + "ack-invalid",
                    RESET,
                    POST,
                )
                rows = (pre, check, unknown, coarse, reset, post)
                output = self.selected(*rows, phases=True)
                self.assertIn("comparison unknown", output)
                self.assertNotIn("Version query failed.", output)
                self.assertNotIn("ACK flags differed", output)
                self.assertNotIn("PRIVATE", output)
                plain = self.selected(pre, unknown, coarse, reset, post, phases=True)
                self.assertIn("six-byte ACK failed", plain)
                self.assertNotIn("PRIVATE", plain)
                for foreign in (
                    dict(unknown, _EXE="/tmp/fprintd"),
                    dict(unknown, _SYSTEMD_INVOCATION_ID="b" * 32),
                ):
                    output = self.selected(
                        pre, check, foreign, coarse, reset, post, phases=True
                    )
                    self.assertIn("ACK flags differed", output)
                    self.assertNotIn("PRIVATE", output)

    def test_other_sources_cannot_supply_a_check_or_its_coarse_result(self):
        self.write_receipt(self.phases_slot)
        pre, check, coarse, reset, post = selected_rows(
            PRE3, CHECK + "ack-echo", VERSION + "ack-invalid", RESET, POST
        )
        for field, value in (
            ("_BOOT_ID", "d" * 32),
            ("_SYSTEMD_INVOCATION_ID", "b" * 32),
            ("_EXE", "/tmp/fprintd"),
            ("_SYSTEMD_UNIT", "other.service"),
        ):
            with self.subTest(field=field):
                rows = [pre, dict(check, **{field: value}), coarse, reset, post]
                output = self.selected(*rows, phases=True)
                self.assertIn(
                    "six-byte ACK failed inner decoding or a field check", output
                )
                self.assertNotIn(CHECK, output)
                rows = [pre, check, dict(coarse, **{field: value}), reset, post]
                output = self.selected(*rows, phases=True)
                self.assertIn("comparison unknown", output)
                self.assertNotIn("Version query failed.", output)
                self.assertNotIn("did not echo", output)
        for bad in (dict(check, _PID="122"), dict(check, __MONOTONIC_TIMESTAMP="0")):
            with self.subTest(bad=bad):
                output = self.selected(pre, bad, coarse, reset, post, phases=True)
                self.assertIn("comparison unknown", output)
                self.assertNotIn("Version query failed.", output)
                self.assertNotIn("did not echo", output)


if __name__ == "__main__":
    unittest.main()
