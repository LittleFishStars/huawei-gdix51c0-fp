# SPDX-License-Identifier: LGPL-2.1-or-later
"""Exercise all three versions of the report against invented journal entries."""

import io
import runpy
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

report = runpy.run_path(str(Path(__file__).with_name("report.py")))["report"]
FIELDS = "pov_count=3 cleared=0 wake_fp=1 wake_ec=0 captures=0"
PRE = f"mrgf-boot-v2 pre=v4 pov_valid=1 available=2 {FIELDS}"
RESET = "mrgf-boot-v1 stage=before-reset"
POST = f"mrgf-boot-v1 state=v4 pov_valid=0 available=0 {FIELDS}"
WAIT = "mrgf-boot-v1 stage=verify-wait"
PRE3 = f"mrgf-boot-v3 pre=v4 pov_valid=1 available=3 {FIELDS}"
VERSION3 = "mrgf-boot-v3 version=ok"
AFTER3 = f"mrgf-boot-v3 after-version=v4 pov_valid=1 available=2 {FIELDS}"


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


class BootReport(unittest.TestCase):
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
        phases = (PRE3, VERSION3, AFTER3, RESET, POST)
        for index in range(len(phases)):
            for change in (
                {"_PID": "122"},
                {"_PID": "0"},
                {"_PID": None},
                {"_SYSTEMD_INVOCATION_ID": "second"},
                {"_SYSTEMD_INVOCATION_ID": ""},
            ):
                with self.subTest(index=index, change=change):
                    rows = sequence(*phases)
                    rows[index].update(change)
                    output = render(*rows)
                    self.assertIn("unknown", output)
                    self.assertNotIn("->", output)
        for index in range(1, len(phases)):
            with self.subTest(regresses_at=index):
                rows = sequence(*phases)
                rows[index]["__MONOTONIC_TIMESTAMP"] = "0"
                self.assertNotIn("->", render(*rows))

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
        for marker in (RESET, PRE, PRE3, VERSION3, AFTER3):
            self.assertRegex(marker, pattern)


if __name__ == "__main__":
    unittest.main()
