#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
"""Test the on-disk slot and fallback with synthetic boots and no hardware."""

import hashlib
import os
import shlex
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BOOT = "11111111-2222-3333-4444-555555555555"
FIRST = "21111111-2222-3333-4444-555555555555"
INITIAL = "31111111-2222-3333-4444-555555555555"


def manifest(path, *files):
    path.write_text(
        "".join(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f}\n" for f in files)
    )


class Selection(unittest.TestCase):
    def setUp(self):
        session = tempfile.TemporaryDirectory(prefix="test-mrgf-slot-")
        self.addCleanup(session.cleanup)
        root = Path(session.name).resolve(strict=True)
        self.base = root / "base"
        self.entry = root / "run" / "trial.env"
        self.entry.parent.mkdir(mode=0o700)
        self.second = self.base / "runs/second"
        self.first = self.base / "runs/first/boot"
        self.first.parent.mkdir(mode=0o700, parents=True)
        self.first.write_text(FIRST + "\n")
        version = self.base / "before-reset"
        version.mkdir()
        self.env = version / "library.env"
        self.env.write_text("SYNTHETIC=1\n")
        self.boot = root / "boot"
        self.boot.write_text(BOOT + "\n")
        self.uptime = root / "uptime"
        self.uptime.write_text("14.01 0.00\n")
        self.model = root / "model"
        self.model.write_text("MRGF-XX\n")
        self.messages = self.base / "spi-messages"
        self.messages.write_text("0\n")
        self.deadline = self.base / "deadline"
        self.deadline.write_text(f"{int(time.time()) + 600}\n")
        (self.base / "initial").write_text(INITIAL + "\n")
        self.machine = root / "machine"
        self.machine.write_text("a" * 32 + "\n")
        self.logs = root / "logs" / ("a" * 32)
        self.logs.mkdir(parents=True)
        self.active = self.logs / "system.journal"
        self.active.touch()
        self.journal = root / "journal"
        self.journal.write_text("#!/usr/bin/bash\necho poweroff.target\n")
        self.journal.chmod(0o700)
        selector = (HERE / "select.sh").read_text()
        replacements = {
            "/opt/mrgf-fp-status": self.base,
            "/run/mrgf-fp-status": self.entry.parent,
            "/proc/sys/kernel/random/boot_id": self.boot,
            "/proc/uptime": self.uptime,
            "/etc/machine-id": self.machine,
            "/var/log/journal": root / "logs",
            "/sys/class/dmi/id/product_name": self.model,
            "/usr/bin/journalctl": self.journal,
        }
        for src, dest in replacements.items():
            self.assertIn(src, selector)
            selector = selector.replace(src, shlex.quote(str(dest)))
        self.script = version / "select.sh"
        self.script.write_text(selector)
        manifest(self.base / "checksums", self.base / "initial")
        manifest(version / "checksums", self.env, self.script)

    def select(self):
        result = subprocess.run(
            ["/usr/bin/bash", self.script], check=False, capture_output=True, timeout=3
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def skipped(self):
        self.select()
        self.assertFalse(self.second.exists())
        self.assertFalse(self.entry.is_symlink())

    def test_once(self):
        self.select()
        self.assertEqual(self.entry.resolve(strict=True), self.env)
        self.assertEqual((self.second / "boot").read_text(), BOOT + "\n")
        self.assertEqual(self.second.stat().st_mode & 0o777, 0o700)
        self.entry.unlink()  # simulate systemd cleaning its RuntimeDirectory
        self.select()
        self.assertFalse(self.entry.is_symlink())
        self.boot.write_text("4" + BOOT[1:] + "\n")
        self.select()
        self.assertFalse(self.entry.is_symlink())
        self.assertEqual(self.first.read_text(), FIRST + "\n")

    def test_reboot_or_missing_evidence(self):
        for case in (
            "echo reboot.target",
            "exit 0",
            "echo poweroff.target; exit 1",
            "echo poweroff.target; echo reboot.target",
        ):
            self.journal.write_text("#!/usr/bin/bash\n" + case + "\n")
            self.skipped()

    def test_bounded_files_and_current_boot(self):
        for i, name in enumerate(("system@a", "system@z", "system@b", "user-1000")):
            part = self.logs / (name + ".journal")
            part.touch()
            os.utime(part, (100 + i, 100 + i))
        args = self.logs / "args"
        self.journal.write_text(
            "#!/usr/bin/bash\n"
            f'printf "%s\\n" "$@" > {shlex.quote(str(args))}\n'
            "echo poweroff.target\n"
        )
        self.select()
        self.assertEqual(self.entry.resolve(strict=True), self.env)
        options = args.read_text().splitlines()
        self.assertEqual(
            [arg for arg in options if arg.startswith("--file=")],
            [f"--file={self.active}", f"--file={self.logs}/system@b.journal"],
        )
        self.assertIn(f"--boot={BOOT.replace('-', '')}-1", options)
        self.assertNotIn("--system", options)

    def test_missing_local_journal(self):
        (self.logs / "system@old.journal").touch()
        self.active.unlink()
        self.skipped()

    def test_unexpected_archive(self):
        (self.logs / "system@bad.journal").symlink_to(self.active)
        self.skipped()

    def test_limits(self):
        for path, value in (
            (self.boot, FIRST),
            (self.boot, INITIAL),
            (self.boot, "not-a-boot"),
            (self.machine, "../other"),
            (self.uptime, "90.00 0.00"),
            (self.messages, "1"),
            (self.model, "other"),
            (self.deadline, "1000000000"),
            (self.base / "checksums", "invalid"),
            (self.env, "changed"),
        ):
            original = path.read_bytes()
            path.write_text(value + "\n")
            self.skipped()
            path.write_bytes(original)
        (self.base / "disabled").touch()
        self.skipped()

    def test_recheck_bus(self):
        self.journal.write_text(
            f"#!/usr/bin/bash\necho 1 > {shlex.quote(str(self.messages))}\necho poweroff.target\n"
        )
        self.skipped()

    def test_recheck_time(self):
        self.journal.write_text(
            f"#!/usr/bin/bash\necho 90.1 0.0 > {shlex.quote(str(self.uptime))}\necho poweroff.target\n"
        )
        self.skipped()

    def test_no_first_slot(self):
        self.first.unlink()
        self.skipped()

    def test_existing_environment(self):
        self.entry.write_text("keep")
        self.skipped()
        self.assertEqual(self.entry.read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
