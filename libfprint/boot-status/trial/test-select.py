#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
"""Run the installed selector text against temporary files and a synthetic journal."""

import fcntl
import hashlib
import os
import shlex
import stat
import subprocess
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
INITIAL = "11111111-aaaa-bbbb-cccc-111111111111"
BOOT = "22222222-aaaa-bbbb-cccc-222222222222"
NEXT = "33333333-aaaa-bbbb-cccc-333333333333"
INVOCATION = "abcdef0123456789" * 2
NOW = 1_800_000_000
DEADLINE = NOW + 7 * 86400


def shell(path):
    return shlex.quote(str(path))


def executable(path, body):
    path.write_text("#!/usr/bin/bash\nset -eu\n" + body + "\n")
    path.chmod(0o700)


class Selection(unittest.TestCase):
    arguments = ()

    def setUp(self):
        session = tempfile.TemporaryDirectory(prefix="mrgf-version-select-")
        self.addCleanup(session.cleanup)
        self.root = Path(session.name).resolve(strict=True)
        self.base = self.root / "base"
        self.state = self.root / "state"
        self.slot = self.state / "slot"
        self.used = self.slot / "used"
        self.entry = self.root / "run" / "trial.env"
        self.old = self.root / "legacy" / "trial.env"
        self.v3_state = self.root / "v3-state"
        self.v3_base = self.root / "v3-base"
        self.v3_run = self.root / "v3-run"
        self.v3_drop = self.root / "75-mrgf-fp-version.conf"
        self.phase_state = self.root / "phase-state"
        self.phase_run = self.root / "phase-run"
        self.phase_base = self.root / "phase-base"
        self.retry_state = self.root / "retry-state"
        self.retry_run = self.root / "retry-run"
        self.counters_state = self.root / "counters-state"
        self.counters_run = self.root / "counters-run"
        self.counters_base = self.root / "counters-base"
        self.ack_state = self.root / "ack-state"
        self.ack_run = self.root / "ack-run"
        self.ack_base = self.root / "ack-base"
        self.bin = self.root / "bin"
        for path in (
            self.base,
            self.state,
            self.slot,
            self.entry.parent,
            self.old.parent,
            self.bin,
        ):
            path.mkdir(mode=0o700)
        self.armed = self.state / "armed"
        self.armed.write_text(f"{INITIAL}\n{DEADLINE}\n")
        self.boot = self.root / "boot"
        self.model = self.root / "model"
        self.clock = self.root / "clock"
        self.uptime = self.root / "uptime"
        self.messages = self.root / "messages"
        self.machine = self.root / "machine"
        for path, value in (
            (self.boot, BOOT),
            (self.model, "MRGF-XX"),
            (self.clock, str(NOW)),
            (self.uptime, "89.99 100.42"),
            (self.messages, "0"),
            (self.machine, "a" * 32),
        ):
            path.write_text(value + "\n")
        self.logs = self.root / "logs" / ("a" * 32)
        self.logs.mkdir(parents=True)
        self.active = self.logs / "system.journal"
        self.active.touch()
        self.args = self.root / "journal.args"
        self.journal_reply()

        self.env = self.base / "library.env"
        self.env.write_text("SYNTHETIC=1\n")
        borrowed = {
            ("--retry-empty",): (
                self.phase_base,
                "fd2dc74eb3bcdcb3ca70bea52a134359dbe85d84a614e77dbafcc911e9131619",
            ),
            ("--ack-early",): (
                self.ack_base,
                "f425ce0c9352f23f3035cda02f9fea65bf567dd3e1f9d37008f469d08fd9fae7",
            ),
        }
        library_base, digest = borrowed.get(self.arguments, (self.base, None))
        if digest:
            library_base.mkdir()
            library_base.chmod(0o755)
        if "--ack-early" in self.arguments:
            self.env.write_bytes((HERE / "ack-early.env").read_bytes())
            self.env.chmod(0o644)
            old_env = self.ack_base / "library.env"
            old_env.write_bytes(self.env.read_bytes())
            old_env.chmod(0o644)
        self.library = library_base / "libfprint-2.so.2"
        self.library.write_bytes(b"synthetic library\n")
        self.library.chmod(0o755)
        self.script = self.base / "select.sh"
        selector = (HERE / "select.sh").read_text()
        for src, dest in {
            "/opt/$name": self.base,
            "/var/lib/$name": self.state,
            "/run/$name": self.entry.parent,
            "/opt/mrgf-fp-version-trial": self.v3_base,
            "/var/lib/mrgf-fp-version-trial": self.v3_state,
            "/run/mrgf-fp-version-trial": self.v3_run,
            "/opt/mrgf-fp-version-phases": self.phase_base,
            "/var/lib/mrgf-fp-version-phases": self.phase_state,
            "/run/mrgf-fp-version-phases": self.phase_run,
            "/var/lib/mrgf-fp-retry-empty": self.retry_state,
            "/run/mrgf-fp-retry-empty": self.retry_run,
            "/var/lib/mrgf-fp-pov-counters": self.counters_state,
            "/run/mrgf-fp-pov-counters": self.counters_run,
            "/opt/mrgf-fp-ack-flags": self.ack_base,
            "/var/lib/mrgf-fp-ack-flags": self.ack_state,
            "/run/mrgf-fp-ack-flags": self.ack_run,
            "/etc/systemd/system/fprintd.service.d/75-mrgf-fp-version.conf": self.v3_drop,
            "/run/mrgf-fp-status/trial.env": self.old,
            "/proc/sys/kernel/random/boot_id": self.boot,
            "/sys/class/dmi/id/product_name": self.model,
            "/proc/uptime": self.uptime,
            "/sys/bus/spi/devices/spi-GDIX51C0:00/statistics/messages": self.messages,
            "/etc/machine-id": self.machine,
            "/var/log/journal": self.logs.parent,
            "/usr/bin/journalctl": self.bin / "journalctl",
        }.items():
            self.assertIn(src, selector)
            selector = selector.replace(src, shell(dest))
        if digest:
            self.assertEqual(selector.count(digest), 1)
            selector = selector.replace(
                digest, hashlib.sha256(self.library.read_bytes()).hexdigest()
            )
        # Substitute the clock and utility search path only in this fixture copy.
        self.assertIn("$EPOCHSECONDS", selector)
        selector = selector.replace("$EPOCHSECONDS", f"$(< {shell(self.clock)})")
        self.assertIn("PATH=/usr/bin ", selector)
        selector = selector.replace(
            "PATH=/usr/bin ", f"PATH={shell(self.bin)}:/usr/bin "
        )
        self.assertNotRegex(
            selector.replace("/dev/fd/$v3_lock", "").replace("/dev/fd/$lock", ""),
            r"(?<![\w/])/(?:dev|etc|opt|proc|run|sys|var)/",
        )
        self.script.write_text(selector)
        self.sums = self.base / "checksums"
        self.sums.write_text(
            "".join(
                f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
                for path in (self.library, self.env, self.script)
                if path.parent == self.base
            )
        )

    def journal_reply(self, body="echo poweroff.target"):
        executable(
            self.bin / "journalctl",
            f'printf "%s\\n" "$@" >> {shell(self.args)}\n' + body,
        )

    def command(self, invocation):
        return {
            "args": [
                "/usr/bin/bash",
                "--noprofile",
                "--norc",
                self.script,
                *self.arguments,
            ],
            "cwd": self.root,
            "env": {} if invocation is None else {"INVOCATION_ID": invocation},
        }

    def select(self, invocation=INVOCATION, timeout=False):
        command = self.command(invocation)
        if timeout:
            command["args"][:0] = ["/usr/bin/timeout", "--kill-after=0.2", "1"]
        result = subprocess.run(
            **command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=5,
        )
        self.assertEqual(result.returncode, 124 if timeout else 0, result.stderr)
        return result.stdout

    def skipped(self, invocation=INVOCATION):
        self.assertEqual(self.select(invocation), b"")
        self.assertFalse(os.path.lexists(self.used))
        self.assertFalse(os.path.lexists(self.entry))

    def spent(self):
        self.assertTrue(self.used.is_dir())
        self.assertFalse(os.path.lexists(self.entry))
        calls = self.args.read_bytes()
        self.assertEqual(self.select("0" * 32), b"")
        self.boot.write_text(NEXT + "\n")
        self.assertEqual(self.select("1" * 32), b"")
        self.assertEqual(self.args.read_bytes(), calls)
        self.assertFalse(os.path.lexists(self.entry))

    def test_one_slot_across_restarts_and_boots(self):
        self.select(INVOCATION.upper())
        self.assertEqual(self.entry.readlink(), self.env)
        self.assertEqual(self.entry.read_bytes(), self.env.read_bytes())
        self.assertEqual(stat.S_IMODE(self.used.stat().st_mode), 0o700)
        for name, value in (("boot", BOOT), ("invocation", INVOCATION)):
            record = self.used / name
            self.assertEqual(record.read_text(), value + "\n")
            self.assertEqual(stat.S_IMODE(record.stat().st_mode), 0o600)
        self.entry.unlink()  # systemd removes the old environment before the next invocation
        self.spent()
        self.assertEqual((self.used / "boot").read_text(), BOOT + "\n")
        self.assertEqual((self.used / "invocation").read_text(), INVOCATION + "\n")
        self.assertEqual(self.armed.read_text(), f"{INITIAL}\n{DEADLINE}\n")

    def test_local_system_journals_and_pid1_filters(self):
        for name, stamp in (("system@a", 100), ("system@z", 90), ("user-1000", 110)):
            part = self.logs / (name + ".journal")
            part.touch()
            os.utime(part, (stamp, stamp))
        self.select()
        self.assertEqual(self.entry.readlink(), self.env)
        files = [self.active, self.logs / "system@a.journal"]
        if self.arguments:
            files.append(self.logs / "system@z.journal")
        self.assertCountEqual(
            self.args.read_text().splitlines(),
            [
                *(f"--file={path}" for path in files),
                "--no-pager",
                "--quiet",
                f"--boot={BOOT.replace('-', '')}-1",
                "--reverse",
                "--lines=2",
                "--output=cat",
                "--output-fields=UNIT",
                "_PID=1",
                "JOB_RESULT=done",
                "UNIT=poweroff.target",
                "UNIT=reboot.target",
            ],
        )

    def test_reboot_missing_failed_or_ambiguous_shutdown(self):
        for text, code in (
            ("reboot.target\n", 0),
            ("", 0),
            ("poweroff.target\n", 1),
            ("poweroff.target\nreboot.target\n", 0),
            ("poweroff.target\npoweroff.target\n", 0),
        ):
            with self.subTest(text=text, code=code):
                self.journal_reply(f"printf %s {shlex.quote(text)}\nexit {code}")
                self.skipped()

    def test_arm_is_exactly_two_valid_lines(self):
        for data in (
            b"",
            f"{INITIAL}\n".encode(),
            f"{INITIAL}\n{DEADLINE}".encode(),
            f"{INITIAL}\n{DEADLINE}\nextra".encode(),
            f"{INITIAL}\n{DEADLINE}\0".encode(),
            f" {INITIAL}\n{DEADLINE}\n".encode(),
            f"{INITIAL.upper()}\n{DEADLINE}\n".encode(),
            f"{INITIAL}\n123456789\n".encode(),
            f"{INITIAL}\n123456789a\n".encode(),
            f"{INITIAL}\n-123456789\n".encode(),
            f"{INITIAL}\n{DEADLINE + 1}\n".encode(),
            f"{INITIAL}\n{NOW}\n".encode(),
            f"{INITIAL}\n{NOW - 1}\n".encode(),
        ):
            with self.subTest(data=data):
                self.armed.write_bytes(data)
                self.skipped()
        self.assertFalse(self.args.exists())

    def test_invocation_is_required(self):
        for invocation in (None, "", "0" * 31, "0" * 33, "z" * 32, INVOCATION + "\n"):
            with self.subTest(invocation=invocation):
                self.skipped(invocation)
        self.assertFalse(self.args.exists())

    def test_early_ineligible_boot(self):
        for path, value in (
            (self.boot, INITIAL),
            (self.boot, "not-a-boot"),
            (self.model, "other"),
            (self.uptime, "90.00 1.00"),
            (self.uptime, "12x 1.00"),
            (self.uptime, "18446744073709551616.00 1.00"),
            (self.messages, "1"),
            (self.messages, ""),
            (self.messages, "0 "),
            (self.machine, "../other"),
        ):
            with self.subTest(path=path.name, value=value):
                original = path.read_bytes()
                path.write_text(value + "\n")
                self.skipped()
                path.write_bytes(original)
        self.state.chmod(0o755)
        self.skipped()
        self.assertFalse(self.args.exists())

    def test_missing_inputs(self):
        for path in (
            self.state,
            self.slot,
            self.entry.parent,
            self.armed,
            self.boot,
            self.model,
            self.uptime,
            self.messages,
            self.machine,
            self.active,
            self.sums,
            self.env,
            self.library,
        ):
            with self.subTest(path=path.name):
                saved = path.with_name(path.name + ".missing")
                path.rename(saved)
                try:
                    self.skipped()
                finally:
                    saved.rename(path)

    def test_symlinks_in_control_files_or_journal(self):
        for path in (
            self.state,
            self.slot,
            self.entry.parent,
            self.armed,
            self.env,
            self.sums,
            self.logs,
            self.active,
        ):
            with self.subTest(path=path.name):
                saved = path.with_name(path.name + ".saved")
                path.rename(saved)
                path.symlink_to(saved)
                try:
                    self.skipped()
                finally:
                    path.unlink()
                    saved.rename(path)
        (self.logs / "system@bad.journal").symlink_to(self.active)
        self.skipped()
        self.assertFalse(self.args.exists())

    def test_existing_markers_and_both_environments_are_preserved(self):
        for path in (self.state / "disabled", self.used, self.entry, self.old):
            for target in (None, self.env, self.root / "absent"):
                with self.subTest(path=path, target=target):
                    if target is None:
                        path.write_text("keep\n")
                    else:
                        path.symlink_to(target)
                    self.select()
                    if target is None:
                        self.assertEqual(path.read_text(), "keep\n")
                    else:
                        self.assertEqual(path.readlink(), target)
                    path.unlink()
                    self.assertFalse(os.path.lexists(self.used))
                    self.assertFalse(os.path.lexists(self.entry))
        self.assertFalse(self.args.exists())

    def test_relative_manifest_checks_library_env_and_selector(self):
        for path in (self.library, self.env, self.script, self.sums):
            with self.subTest(path=path.name):
                original = path.read_bytes()
                path.write_bytes(original + b": changed\n")
                self.skipped()
                path.write_bytes(original)
        self.select()
        self.assertEqual(self.entry.readlink(), self.env)

    def test_recheck_after_journal_and_before_reserving(self):
        for path, value in (
            (self.clock, str(DEADLINE)),
            (self.uptime, "90.00 1.00"),
            (self.messages, "1"),
        ):
            with self.subTest(path=path.name):
                original = path.read_bytes()
                self.journal_reply(
                    f"echo {shlex.quote(value)} > {shell(path)}\necho poweroff.target"
                )
                self.skipped()
                path.write_bytes(original)
        for path in (self.state / "disabled", self.old, self.entry):
            with self.subTest(path=path):
                self.journal_reply(f"echo keep > {shell(path)}\necho poweroff.target")
                self.select()
                self.assertEqual(path.read_text(), "keep\n")
                self.assertFalse(os.path.lexists(self.used))
                path.unlink()

    def test_manager_holds_same_readonly_directory_inode(self):
        fd = os.open(self.state, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.skipped()
            self.assertFalse(self.args.exists())
        finally:
            os.close(fd)
        self.select()
        self.assertEqual(self.entry.readlink(), self.env)

    def test_concurrent_selectors_record_only_the_winner(self):
        self.journal_reply("IFS= read -r _ || exit 1\necho poweroff.target")
        with subprocess.Popen(
            **self.command(INVOCATION), stdin=subprocess.PIPE
        ) as winner:
            try:
                limit = time.monotonic() + 3
                while not self.args.exists():
                    self.assertIsNone(winner.poll())
                    self.assertLess(
                        time.monotonic(), limit, "winner did not enter journal"
                    )
                    time.sleep(0.01)
                with ThreadPoolExecutor(max_workers=6) as pool:
                    list(pool.map(self.select, [f"{i:032x}" for i in range(6)]))
                self.assertFalse(os.path.lexists(self.used))
            finally:
                winner.communicate(b"release\n", timeout=3)
        self.assertEqual(winner.returncode, 0)
        self.assertEqual(self.entry.readlink(), self.env)
        self.assertEqual((self.used / "invocation").read_text(), INVOCATION + "\n")
        self.assertEqual(self.args.read_text().splitlines().count("--quiet"), 1)

    def test_timeout_before_reservation_leaves_one_chance(self):
        self.journal_reply("exec /usr/bin/sleep 15")
        self.select(timeout=True)
        self.assertTrue(self.args.exists())
        self.assertFalse(os.path.lexists(self.used))
        self.assertFalse(os.path.lexists(self.entry))
        self.journal_reply()
        self.select()
        self.assertEqual(self.entry.readlink(), self.env)

    def test_failed_mkdir_can_retry(self):
        shim = self.bin / "mkdir"
        executable(shim, "exit 1")
        self.skipped()
        shim.unlink()
        self.select()
        self.assertEqual(self.entry.readlink(), self.env)

    def test_partial_receipt_consumes_reservation(self):
        executable(
            self.bin / "mkdir",
            '/usr/bin/mkdir "$@"\n/usr/bin/mkdir slot/used/invocation',
        )
        self.select()
        self.assertEqual((self.used / "boot").read_text(), BOOT + "\n")
        self.assertTrue((self.used / "invocation").is_dir())
        self.spent()

    def test_timeout_after_reservation_consumes_it(self):
        executable(self.bin / "sync", "exec /usr/bin/sleep 15")
        self.select(timeout=True)
        self.assertEqual((self.used / "invocation").read_text(), INVOCATION + "\n")
        self.spent()

    def test_receipts_and_both_directories_flushed_before_publication(self):
        flush = self.root / "flush.args"
        executable(
            self.bin / "sync",
            f"[[ ! -e {shell(self.entry)} && ! -L {shell(self.entry)} ]]\n"
            f'printf "%s\\n" "$@" > {shell(flush)}\nexec /usr/bin/sync "$@"',
        )
        self.select()
        self.assertEqual(self.entry.readlink(), self.env)
        option, *paths = flush.read_text().splitlines()
        self.assertEqual(option, "--")
        self.assertEqual(
            [self.state / p for p in paths],
            [self.used / "boot", self.used / "invocation", self.used, self.slot],
        )

    def test_flush_error_consumes_reservation(self):
        executable(self.bin / "sync", "exit 1")
        self.select()
        self.spent()

    def test_final_bus_check_after_reservation(self):
        executable(
            self.bin / "sync", f'/usr/bin/sync "$@"\necho 1 > {shell(self.messages)}'
        )
        self.select()
        self.spent()

    def test_environment_appearing_at_link_is_preserved(self):
        executable(
            self.bin / "ln", f'echo keep > {shell(self.entry)}\nexec /usr/bin/ln "$@"'
        )
        self.select()
        self.assertFalse(self.entry.is_symlink())
        self.assertEqual(self.entry.read_text(), "keep\n")
        self.entry.unlink()
        self.spent()


class PhaseSelection(Selection):
    arguments = ("--version-phases",)

    def test_poweroff_and_conflict_in_older_rotations(self):
        previous = self.logs / "system@previous.journal"
        conflict = self.logs / "system@conflict.journal"
        recent = self.logs / "system@recent.journal"
        previous.write_text("poweroff.target\n")
        conflict.write_text("reboot.target\n")
        recent.touch()
        for stamp, path in enumerate((previous, conflict, recent), start=100):
            os.utime(path, (stamp, stamp))
        (self.logs / "user-1000@previous.journal").write_text("reboot.target\n")
        self.journal_reply(
            'for arg; do case "$arg" in --file=*) cat -- "${arg#--file=}" ;; esac; done'
        )
        self.skipped()
        conflict.write_text("")
        os.utime(conflict, (101, 101))
        self.select()
        self.assertEqual(self.entry.readlink(), self.env)
        self.assertEqual((self.used / "boot").read_text(), BOOT + "\n")

    @staticmethod
    def record(path, text):
        path.write_text(text + "\n")
        path.chmod(0o600)

    def v3_claim(self, boot=INITIAL):
        slot = self.v3_state / "slot"
        used = slot / "used"
        for path in (self.v3_state, slot, used):
            path.mkdir(mode=0o700)
        self.record(used / "boot", boot)
        self.record(used / "invocation", "0" * 32)
        return used

    def test_completed_v3_reservation_from_another_boot(self):
        used = self.v3_claim()
        self.select()
        self.assertEqual(self.entry.readlink(), self.env)
        self.assertEqual((used / "boot").read_text(), INITIAL + "\n")
        self.assertEqual((used / "invocation").read_text(), "0" * 32 + "\n")

    def test_disabled_v3_without_reservation(self):
        self.v3_state.mkdir(mode=0o700)
        self.record(self.v3_state / "disabled", "disabled")
        self.select()
        self.assertEqual(self.entry.readlink(), self.env)

    def test_current_boot_claim_even_after_disable(self):
        self.v3_claim(BOOT)
        self.skipped()
        self.record(self.v3_state / "disabled", "disabled")
        self.skipped()
        self.boot.write_text(NEXT + "\n")
        self.select()
        self.assertEqual(self.entry.readlink(), self.env)

    def test_v3_setup_incomplete_or_armed(self):
        for path in (self.v3_drop, self.v3_base, self.v3_run, self.v3_state):
            with self.subTest(path=path):
                path.touch()
                self.skipped()
                path.unlink()
                path.symlink_to(self.root / "missing")
                self.skipped()
                path.unlink()
        self.v3_state.mkdir(mode=0o700)
        (self.v3_state / "slot").mkdir(mode=0o700)
        self.skipped()
        self.record(self.v3_state / "armed", f"{INITIAL}\n{DEADLINE}")
        self.skipped()
        self.assertFalse(self.args.exists())

    def test_v3_state_lock_or_published_environment(self):
        self.v3_claim()
        fd = os.open(self.v3_state, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.skipped()
        finally:
            os.close(fd)
        self.v3_run.mkdir(mode=0o700)
        entry = self.v3_run / "trial.env"
        for target in (self.env, self.root / "missing"):
            entry.symlink_to(target)
            self.skipped()
            self.assertEqual(entry.readlink(), target)
            entry.unlink()
        entry.touch()
        self.skipped()
        self.assertTrue(entry.is_file())

    def test_partial_or_malformed_v3_receipts_even_after_revocation(self):
        used = self.v3_claim()
        self.record(self.v3_state / "disabled", "disabled")
        for path in (used / "boot", used / "invocation"):
            original = path.read_bytes()
            path.unlink()
            self.skipped()
            for invalid in (b"", original[:-1], original + b"\n", b"?" + original[1:]):
                path.write_bytes(invalid)
                path.chmod(0o600)
                self.skipped()
            path.write_bytes(original)
            path.chmod(0o644)
            self.skipped()
            path.chmod(0o600)
        for path in (
            self.v3_state,
            used.parent,
            used,
            used / "boot",
            used / "invocation",
            self.v3_state / "disabled",
        ):
            with self.subTest(path=path):
                saved = path.with_suffix(".saved")
                path.rename(saved)
                path.symlink_to(saved)
                self.skipped()
                path.unlink()
                saved.rename(path)
        self.record(self.v3_state / "disabled", "DISABLED")
        self.skipped()
        self.assertFalse(self.args.exists())

    def test_v3_install_appearing_during_journal_wait(self):
        self.journal_reply(
            f"mkdir -m700 -- {shell(self.v3_state)}\necho poweroff.target"
        )
        self.skipped()
        self.assertTrue(self.v3_state.is_dir())

    def test_v3_environment_rechecked_with_completed_receipt(self):
        self.v3_claim()
        self.v3_run.mkdir(mode=0o700)
        entry = self.v3_run / "trial.env"
        self.journal_reply(f"touch {shell(entry)}\necho poweroff.target")
        self.skipped()
        self.assertTrue(entry.is_file())


class RetrySelection(PhaseSelection):
    arguments = ("--retry-empty",)

    def setUp(self):
        super().setUp()
        self.armed.chmod(0o600)
        self.phase_used = self.phase_state / "slot/used"
        for path in (
            self.phase_state,
            self.phase_used.parent,
            self.phase_used,
            self.phase_run,
        ):
            path.mkdir(mode=0o700)
        for field, value in (("boot", INITIAL), ("invocation", "e" * 32)):
            self.record(self.phase_used / field, value)
            self.record(self.state / f"source-{field}", value)

    def test_phase_receipts_stay_intact_and_publish_once(self):
        claimed = {p: p.read_bytes() for p in self.phase_used.iterdir()}
        self.assertEqual(self.select(), b"mrgf-fp-retry-empty environment published\n")
        self.assertEqual(self.entry.readlink(), self.env)
        self.entry.unlink()
        self.assertEqual(self.select(), b"")
        self.assertFalse(self.entry.is_symlink())
        self.assertEqual(
            claimed, {p: p.read_bytes() for p in self.phase_used.iterdir()}
        )

    def test_source_files_must_match_parent_and_be_private(self):
        for field, value in (("boot", NEXT), ("invocation", "d" * 32)):
            for path in (self.state / f"source-{field}", self.phase_used / field):
                with self.subTest(path=path):
                    self.record(path, value)
                    self.skipped()
                    path.unlink()
                    self.skipped()
                    self.record(path, INITIAL if field == "boot" else "e" * 32)
                    path.chmod(0o644)
                    self.skipped()
                    path.chmod(0o600)
        self.record(self.state / "source-boot", BOOT)
        self.record(self.phase_used / "boot", BOOT)
        self.skipped()
        self.assertFalse(self.args.exists())

    def test_rejects_missing_or_replaced_parent_and_borrowed_library(self):
        for path in (
            self.phase_state,
            self.phase_used.parent,
            self.phase_used,
            self.phase_used / "boot",
            self.state / "source-invocation",
            self.phase_base,
            self.library,
        ):
            with self.subTest(path=path):
                saved = path.with_name(path.name + ".bak")
                path.rename(saved)
                self.skipped()
                path.symlink_to(saved)
                self.skipped()
                path.unlink()
                saved.rename(path)
        for path in (self.phase_base, self.library):
            path.chmod(0o777)
            self.skipped()
            path.chmod(0o755)
        self.select()
        self.assertEqual(self.entry.readlink(), self.env)

    def test_parent_locked_disabled_or_published(self):
        fd = os.open(self.phase_state, os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.skipped()
        finally:
            os.close(fd)
        for path in (self.phase_run / "trial.env", self.phase_state / "disabled"):
            path.touch()
            self.skipped()
            path.unlink()
        self.assertFalse(self.args.exists())
        self.journal_reply(
            f"touch {shell(self.phase_run / 'trial.env')}\necho poweroff.target"
        )
        self.skipped()

    def test_parent_changed_after_reservation_prevents_publication(self):
        executable(self.bin / "sync", f"touch {shell(self.phase_state / 'disabled')}")
        self.assertEqual(self.select(), b"")
        self.spent()


class CountersSelection(PhaseSelection):
    arguments = ("--pov-counters",)
    published = b"mrgf-fp-pov-counters environment published\n"

    def predecessors(self):
        return (
            (self.retry_state, self.retry_run, INITIAL, "f" * 32),
            (self.phase_state, self.phase_run, INITIAL.replace("1", "4"), "e" * 32),
        )

    def setUp(self):
        super().setUp()
        self.armed.chmod(0o600)
        self.phase_used = self.phase_state / "slot/used"
        self.retry_used = self.retry_state / "slot/used"
        self.sources = []
        saved = self.state
        for state, runtime, boot, invocation in self.predecessors():
            used = state / "slot/used"
            for directory in (state, used.parent, used, runtime):
                directory.mkdir(mode=0o700)
            for field, value in (("boot", boot), ("invocation", invocation)):
                self.record(used / field, value)
                self.record(saved / f"source-{field}", value)
            self.sources.append((used, runtime, saved))
            saved = state

    def test_profile_uses_expected_library_and_predecessors_stay_spent(self):
        paths = [
            path
            for used, _, saved in self.sources
            for field in ("boot", "invocation")
            for path in (used / field, saved / f"source-{field}")
        ]
        before = {p: p.read_bytes() for p in paths}
        self.assertFalse(self.phase_base.exists())
        self.assertEqual(self.select(), self.published)
        self.assertEqual(self.entry.readlink(), self.env)
        self.entry.unlink()
        self.spent()
        self.assertEqual(before, {p: p.read_bytes() for p in paths})

    def test_all_prior_receipts_must_still_match(self):
        for used, runtime, saved in self.sources:
            parent = used.parent.parent
            fd = os.open(parent, os.O_DIRECTORY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.skipped()
            finally:
                os.close(fd)
            for path in (parent / "disabled", runtime / "trial.env"):
                path.touch()
                self.skipped()
                path.unlink()
            for path in (
                used / "boot",
                used / "invocation",
                saved / "source-boot",
                saved / "source-invocation",
            ):
                data = path.read_bytes()
                path.unlink()
                self.skipped()
                self.record(path, BOOT if "boot" in path.name else "3" * 32)
                self.skipped()
                path.write_bytes(data)
                path.chmod(0o644)
                self.skipped()
                path.chmod(0o600)
        self.assertFalse(self.args.exists())

    def test_prior_environment_or_receipt_changed_during_selection(self):
        self.journal_reply(
            f"touch {shell(self.retry_run / 'trial.env')}\necho poweroff.target"
        )
        self.skipped()
        (self.retry_run / "trial.env").unlink()
        self.journal_reply()
        executable(self.bin / "sync", f"touch {shell(self.phase_state / 'disabled')}")
        self.assertEqual(self.select(), b"")
        self.spent()


class AckFlagsSelection(CountersSelection):
    arguments = ("--ack-flags",)
    published = b"mrgf-fp-ack-flags environment published\n"

    def predecessors(self):
        return (
            (self.counters_state, self.counters_run, INITIAL.replace("1", "6"), "c" * 32),
            *super().predecessors(),
        )

    def setUp(self):
        super().setUp()
        self.counters_used = self.counters_state / "slot/used"

    def test_distinct_prior_boots_and_invocations_even_when_copies_match(self):
        for i, (used, _, saved) in enumerate(self.sources):
            for field in ("boot", "invocation"):
                record, copy = used / field, saved / f"source-{field}"
                original = record.read_bytes()
                for other, _, _ in self.sources[i + 1 :]:
                    with self.subTest(record=record, other=other):
                        duplicate = (other / field).read_bytes()
                        record.write_bytes(duplicate)
                        copy.write_bytes(duplicate)
                        self.skipped()
                        record.write_bytes(original)
                        copy.write_bytes(original)
            self.skipped((used / "invocation").read_text().strip().upper())
            self.boot.write_bytes((used / "boot").read_bytes())
            self.skipped()
            self.boot.write_text(BOOT + "\n")
        self.assertFalse(self.args.exists())
        self.assertEqual(self.select(), self.published)

    def test_earlier_entries_block_without_consuming_or_clearing_them(self):
        self.v3_claim()
        self.v3_run.mkdir(mode=0o700)
        entries = [self.old, self.v3_run / "trial.env"]
        entries.extend(runtime / "trial.env" for _, runtime, _ in self.sources)
        for entry in entries:
            for target in (self.env, self.root / "missing"):
                with self.subTest(entry=entry, target=target):
                    entry.symlink_to(target)
                    self.assertEqual(self.select(), b"")
                    self.assertFalse(os.path.lexists(self.entry))
                    self.assertFalse(os.path.lexists(self.used))
                    self.assertEqual(entry.readlink(), target)
                    entry.unlink()
        self.assertFalse(self.args.exists())
        self.assertEqual(self.select(), self.published)

    def test_recreated_service_directories_do_not_restore_spent_slot(self):
        self.assertEqual(self.select(), self.published)
        self.entry.unlink()
        for directory in [self.entry.parent, *(run for _, run, _ in self.sources)]:
            directory.rmdir()
            directory.mkdir(mode=0o700)
        self.spent()

    def test_prior_runtime_directory_can_be_absent_but_not_redirected(self):
        for directory in [self.old.parent, *(run for _, run, _ in self.sources)]:
            directory.rmdir()
            directory.symlink_to(self.entry.parent, target_is_directory=True)
            self.skipped()
            directory.unlink()
        self.assertFalse(self.args.exists())
        self.assertEqual(self.select(), self.published)

    def test_replaced_predecessor_directory_during_journal_falls_back(self):
        old, saved = self.counters_state, self.root / "original-counters-state"
        self.journal_reply(
            f"mv -- {shell(old)} {shell(saved)}\n"
            f"cp -a -- {shell(saved)} {shell(old)}\necho poweroff.target"
        )
        self.skipped()
        self.assertNotEqual(old.stat().st_ino, saved.stat().st_ino)

    def test_predecessor_environment_appearing_after_reservation(self):
        older = self.counters_run / "trial.env"
        executable(self.bin / "sync", f"ln -sT -- {shell(self.env)} {shell(older)}")
        self.assertEqual(self.select(), b"")
        self.assertEqual(older.readlink(), self.env)
        self.spent()

    def test_source_receipt_changed_after_reservation_prevents_publication(self):
        copy = self.counters_state / "source-invocation"
        executable(self.bin / "sync", f"echo {'7' * 32} > {shell(copy)}")
        self.assertEqual(self.select(), b"")
        self.spent()


class AckEarlySelection(AckFlagsSelection):
    arguments = ("--ack-early",)
    published = b"mrgf-fp-ack-early environment published\n"

    def predecessors(self):
        return (
            (self.ack_state, self.ack_run, INITIAL.replace("1", "7"), "b" * 32),
            *super().predecessors(),
        )

    def setUp(self):
        super().setUp()
        self.ack_used = self.ack_state / "slot/used"

    def test_separate_controls_load_only_the_deployed_ack_library(self):
        self.assertEqual(self.env.read_bytes(), (HERE / "ack-flags.env").read_bytes())
        self.assertEqual(self.library.parent, self.ack_base)
        self.assertFalse((self.base / self.library.name).exists())
        self.assertNotIn(self.library.name, self.sums.read_text())
        self.assertEqual(self.select(), self.published)
        self.assertEqual(self.entry.readlink(), self.env)
        self.assertFalse((self.ack_run / "trial.env").exists())

    def test_missing_or_redirected_ack_library_cannot_use_a_local_copy(self):
        copy = self.base / self.library.name
        self.library.rename(copy)
        self.skipped()
        self.library.symlink_to(copy)
        self.skipped()
        self.library.unlink()
        copy.rename(self.library)
        for path in (self.ack_base, self.library):
            path.chmod(0o777)
            self.skipped()
            path.chmod(0o755)
        saved = self.root / "original-ack-base"
        self.ack_base.rename(saved)
        self.ack_base.symlink_to(saved, target_is_directory=True)
        self.skipped()

    def test_ack_library_checked_before_and_after_reservation(self):
        original = self.library.read_bytes()
        change = f"echo changed > {shell(self.library)}"
        self.journal_reply(f"{change}\necho poweroff.target")
        self.skipped()
        self.library.write_bytes(original)
        self.journal_reply()
        executable(self.bin / "sync", f'/usr/bin/sync "$@"\n{change}')
        self.assertEqual(self.select(), b"")
        self.library.write_bytes(original)
        self.spent()

    def test_old_ack_slot_required_even_with_a_matching_saved_receipt(self):
        saved = self.root / "original-ack-used"
        self.ack_used.rename(saved)
        self.skipped()
        self.ack_used.symlink_to(saved, target_is_directory=True)
        self.skipped()
        self.assertFalse(self.args.exists())
        self.ack_used.unlink()
        saved.rename(self.ack_used)
        executable(self.bin / "sync", f"mv -- {shell(self.ack_used)} {shell(saved)}")
        self.assertEqual(self.select(), b"")
        saved.rename(self.ack_used)
        self.spent()

    def test_old_ack_environment_appearing_after_reservation(self):
        older = self.ack_run / "trial.env"
        executable(self.bin / "sync", f"ln -sT -- {shell(self.ack_base / 'library.env')} {shell(older)}")
        self.assertEqual(self.select(), b"")
        self.assertEqual(older.readlink(), self.ack_base / "library.env")
        older.unlink()
        self.spent()


if __name__ == "__main__":
    unittest.main()
