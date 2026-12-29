# SPDX-License-Identifier: LGPL-2.1-or-later
"""Exercise the report against invented journal entries, including v1 boots."""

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


if __name__ == "__main__":
    unittest.main()
