# SPDX-License-Identifier: LGPL-2.1-or-later
"""Exercise install, status and disable on disk with an offline systemd view."""

import fcntl
import importlib.util
import io
import os
import stat
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from threading import Event
from unittest.mock import patch

HERE = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


trial = load("trial")
selector = load("test-select")
LEGACY = "/run/mrgf-fp-status/trial.env"
TIMEOUT = "/usr/bin/timeout --kill-after=0.2 1 /usr/bin/bash --noprofile --norc"
OLD_SELECTOR = "/opt/mrgf-fp-status/before-reset/select.sh"


def exec_value(argv, ignore="yes"):
    return (
        f"{{ path={argv.split()[0]} ; argv[]={argv} ; ignore_errors={ignore} ; "
        "start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }"
    )


def show(active, merged=False):
    # Same vendor settings as the host, followed by the trial when loaded.
    drops = [
        trial.DROP.parent / f for f in ("50-huawei-mrgf.conf", "70-mrgf-fp-status.conf")
    ]
    dirs = ["mrgf-fp-status"]
    writable = ["/sys/devices", "-/opt/mrgf-fp-status/runs"]
    envs = [f"{LEGACY} (ignore_errors=yes)"]
    commands = [exec_value(f"{TIMEOUT} {OLD_SELECTOR}")]
    if active:
        drops.append(trial.DROP)
        dirs.append(trial.NAME)
        writable.append(f"-{trial.STATE}/slot")
        envs.append(f"{trial.ENTRY} (ignore_errors=yes)")
        commands += [
            exec_value(f"/usr/bin/rm -f -- {trial.ENTRY}"),
            exec_value(f"{TIMEOUT} {trial.BASE}/select.sh"),
        ]
    return "\n".join(
        (
            "LoadState=loaded",
            "NeedDaemonReload=no",
            "DropInPaths=" + " ".join(map(str, drops)),
            "RuntimeDirectory=" + " ".join(dirs),
            "RuntimeDirectoryMode=0700",
            "RuntimeDirectoryPreserve=no",
            "ReadWritePaths=" + " ".join(writable),
            "EnvironmentFiles=" + (" " if merged else "\nEnvironmentFiles=").join(envs),
            "ExecStartPre=" + (" " if merged else "\nExecStartPre=").join(commands),
            "ExecStart=" + exec_value("/usr/lib/fprintd", "no"),
        )
    )


class Management(unittest.TestCase):
    def setUp(self):
        # Reuse the selector's synthetic machine, journal, clock and installed script text.
        fs = self.fs = selector.Selection()
        self.addCleanup(fs.doCleanups)
        fs.setUp()
        self.files = {
            trial.LIB: fs.library.read_bytes(),
            "library.env": fs.env.read_bytes(),
            "select.sh": fs.script.read_bytes(),
            trial.DROP.name: (HERE / trial.DROP.name).read_bytes(),
            "report.py": b"# synthetic report\n",
        }
        self.files["checksums"] = trial.manifest(self.files)
        fs.base.rename(fs.root / "source")
        fs.state.rename(fs.root / "fixture-state")
        fs.boot.write_text(selector.INITIAL + "\n")
        drop = fs.root / "fprintd.service.d" / trial.DROP.name
        drop.parent.mkdir()
        self.enterContext(
            patch.multiple(
                trial,
                BASE=fs.base,
                STATE=fs.state,
                ENTRY=fs.entry,
                DROP=drop,
                NORMAL=fs.root / "normal",
                MODEL=fs.model,
                BOOT=fs.boot,
            )
        )
        self.now = self.enterContext(
            patch.object(trial.time, "time", return_value=selector.NOW)
        )
        self.resolve = self.enterContext(patch.object(trial, "check_resolution"))
        self.run = self.enterContext(
            patch.object(trial, "run", side_effect=self.systemctl)
        )
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.view = show(False)

    def systemctl(self, program, action, *args):
        self.assertEqual(program, "/usr/bin/systemctl")
        if action == "daemon-reload":
            self.assertEqual(args, ())
            self.view = show(trial.DROP.exists())
            return ""
        self.assertEqual((action, args[-1]), ("show", trial.UNIT))
        fields = args[0].removeprefix("--property=").split(",")
        return "\n".join(
            line for line in self.view.splitlines() if line.partition("=")[0] in fields
        )

    def status(self):
        self.output.seek(0)
        self.output.truncate()
        trial.status(self.files)
        return self.output.getvalue()

    def test_payload_then_reload_then_atomic_arm(self):
        fs = self.fs
        self.assertIn("未安装", self.status())
        events = []
        link = os.link

        def verify(directories):
            if directories == [trial.NORMAL]:
                return
            self.assertEqual(directories, [trial.BASE, trial.NORMAL])
            for name, data in self.files.items():
                self.assertEqual((fs.base / name).read_bytes(), data)
            self.assertFalse(trial.DROP.exists())
            events.append("payload")

        def systemctl(program, action, *args):
            self.assertEqual(trial.DROP.read_bytes(), self.files[trial.DROP.name])
            self.assertFalse(fs.armed.exists())
            fs.boot.write_text(
                selector.BOOT + "\n"
            )  # otherwise eligible on the next boot
            fs.skipped()
            events.append(action)
            return self.systemctl(program, action, *args)

        def publish(src, dst):
            if dst == fs.armed:
                self.assertFalse(fs.armed.exists())
                self.assertEqual(
                    src.read_text(), f"{selector.INITIAL}\n{selector.DEADLINE}\n"
                )
                self.assertEqual(stat.S_IMODE(src.stat().st_mode), 0o600)
            link(src, dst)
            if dst == trial.DROP:
                events.append("drop")
            if dst == fs.armed:
                events.append("armed")
                fs.skipped()  # complete record now visible, manager still owns the directory lock

        self.resolve.side_effect = verify
        self.run.side_effect = systemctl
        with patch.object(os, "link", publish):
            trial.install(self.files)
        self.assertEqual(events, ["payload", "drop", "daemon-reload", "show", "armed"])
        fs.select()
        self.assertEqual(fs.entry.readlink(), fs.env)
        self.assertEqual((fs.used / "boot").read_text(), selector.BOOT + "\n")

    def test_interrupted_verification_and_reload_reuse_complete_files(self):
        fs = self.fs
        fs.base.mkdir(mode=0o755)
        fs.base.chmod(0o755)
        fs.env.write_bytes(self.files["library.env"])
        fs.env.chmod(0o644)
        env_inode = fs.env.stat().st_ino
        self.resolve.side_effect = [None, ValueError("loader")]
        with self.assertRaisesRegex(ValueError, "loader"):
            trial.install(self.files)
        self.assertFalse(trial.DROP.exists())
        self.assertFalse(fs.armed.exists())
        files = {p: p.stat().st_ino for p in fs.base.iterdir()}
        self.resolve.side_effect = None
        self.run.side_effect = InterruptedError("daemon-reload")
        with self.assertRaises(InterruptedError):
            trial.install(self.files)
        files[trial.DROP] = trial.DROP.stat().st_ino
        self.run.side_effect = [
            "",
            show(False),
        ]  # reload returned, effective unit still wrong
        with self.assertRaises(ValueError):
            trial.install(self.files)
        self.assertFalse(fs.armed.exists())
        self.run.side_effect = self.systemctl
        self.assertIn("尚未启用", self.status())
        fs.skipped()
        trial.install(self.files)
        self.assertEqual(fs.env.stat().st_ino, env_inode)
        self.assertEqual({p: p.stat().st_ino for p in files}, files)
        self.assertIn("已就绪", self.status())

    def test_foreign_payload_or_drop_survives_install(self):
        self.fs.base.mkdir(mode=0o755)
        self.fs.base.chmod(0o755)
        for path, mode in ((trial.DROP, 0o644), (self.fs.library, 0o755)):
            with self.subTest(path=path):
                path.write_bytes(b"existing\n")
                path.chmod(mode)
                with self.assertRaisesRegex(ValueError, "现有文件"):
                    trial.install(self.files)
                self.assertEqual(path.read_bytes(), b"existing\n")
                self.assertFalse(self.fs.armed.exists())
                self.run.assert_not_called()
                path.unlink()

    def test_concurrent_and_later_install_preserve_first_boot_and_deadline(self):
        fs = self.fs
        held, contended = Event(), Event()
        flock = fcntl.flock

        def observe_lock(fd, operation):
            if held.is_set() and not contended.is_set():
                with self.assertRaises(BlockingIOError):
                    flock(fd, operation | fcntl.LOCK_NB)
                contended.set()
            return flock(fd, operation)

        def systemctl(program, action, *args):
            if action == "daemon-reload" and not held.is_set():
                held.set()
                self.assertTrue(
                    contended.wait(5),
                    "second installer did not contend for the state lock",
                )
            return self.systemctl(program, action, *args)

        self.run.side_effect = systemctl
        with (
            patch.object(fcntl, "flock", observe_lock),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            first = pool.submit(trial.install, self.files)
            self.assertTrue(held.wait(5), "first installer did not reach reload")
            fs.boot.write_text(selector.BOOT + "\n")
            second = pool.submit(trial.install, self.files)
            first.result(timeout=6)
            second.result(timeout=6)
        record = f"{selector.INITIAL}\n{selector.DEADLINE}\n"
        self.assertEqual(fs.armed.read_text(), record)
        self.now.return_value = selector.DEADLINE + 1
        trial.install(self.files)
        self.assertEqual(fs.armed.read_text(), record)
        self.assertIn("已过期", self.status())

    def test_used_and_disabled_keep_receipt_and_stop_future_activations(self):
        fs = self.fs
        trial.install(self.files)
        fs.boot.write_text(selector.BOOT + "\n")
        fs.select()
        self.assertEqual(fs.entry.readlink(), fs.env)
        self.assertIn("已占用", self.status())
        trial.install(self.files)
        self.assertIn("已占用", self.status())
        trial.disable(self.files)
        self.assertFalse(os.path.lexists(fs.entry))
        trial.install(self.files)
        fs.select()
        self.assertFalse(os.path.lexists(fs.entry))
        self.assertFalse(trial.DROP.exists())
        self.assertIn("已撤销", self.status())
        self.assertEqual((fs.used / "boot").read_text(), selector.BOOT + "\n")
        self.assertEqual(
            (fs.used / "invocation").read_text(), selector.INVOCATION + "\n"
        )
        self.assertEqual(
            fs.armed.read_text(), f"{selector.INITIAL}\n{selector.DEADLINE}\n"
        )

    def test_failed_disable_revokes_unused_slot_despite_cached_unit(self):
        fs = self.fs
        trial.install(self.files)
        fs.boot.write_text(selector.BOOT + "\n")
        fs.entry.symlink_to(fs.env)
        self.run.side_effect = InterruptedError("daemon-reload")
        with self.assertRaises(InterruptedError):
            trial.disable(self.files)
        self.assertEqual((fs.state / "disabled").read_bytes(), b"disabled\n")
        self.assertFalse(trial.DROP.exists())
        self.assertFalse(os.path.lexists(fs.entry))
        fs.skipped()  # old effective unit still invokes the selector on this boot
        self.run.side_effect = self.systemctl
        with self.assertRaisesRegex(ValueError, "disable"):
            self.status()
        trial.disable(self.files)
        trial.install(
            self.files
        )  # disabled is the only terminal marker on this unused slot
        self.assertFalse(trial.DROP.exists())
        self.assertIn("已撤销", self.status())
        self.assertTrue(fs.armed.is_file())

    def test_disable_marks_before_foreign_drop_and_preserves_other_link(self):
        fs = self.fs
        trial.install(self.files)
        foreign = fs.root / "other.env"
        foreign.write_text("OTHER=1\n")
        fs.entry.symlink_to(foreign)
        trial.DROP.write_text("# third-party drop-in\n")
        with self.assertRaises(ValueError):
            trial.disable(self.files)
        self.assertTrue((fs.state / "disabled").is_file())
        self.assertEqual(fs.entry.readlink(), foreign)
        self.assertEqual(trial.DROP.read_text(), "# third-party drop-in\n")

    def test_status_checks_effective_order_in_both_systemctl_formats(self):
        trial.install(self.files)
        for merged in (False, True):
            with self.subTest(merged=merged):
                self.view = show(True, merged)
                self.assertIn("已就绪", self.status())
                loaded = trial.loaded()
                envs, pre = loaded["EnvironmentFiles"], loaded["ExecStartPre"]
                self.assertLess(envs.index(LEGACY), envs.index(str(trial.ENTRY)))
                self.assertLess(pre.index(OLD_SELECTOR), pre.index("/usr/bin/rm"))
                self.assertLess(
                    pre.index("/usr/bin/rm"), pre.index(str(trial.BASE / "select.sh"))
                )
        normal = show(True)
        cleanup = exec_value(f"/usr/bin/rm -f -- {trial.ENTRY}")
        select = exec_value(f"{TIMEOUT} {trial.BASE}/select.sh")
        for stale in (
            show(False),
            normal.replace("NeedDaemonReload=no", "NeedDaemonReload=yes"),
            normal + f"\nEnvironmentFiles={LEGACY} (ignore_errors=yes)",
            normal.replace(
                f"{cleanup}\nExecStartPre={select}", f"{select}\nExecStartPre={cleanup}"
            ),
        ):
            with self.subTest(stale=stale):
                self.view = stale
                with self.assertRaises(ValueError):
                    self.status()
        self.view = normal
        self.fs.env.write_text("changed\n")
        with self.assertRaises(ValueError):
            self.status()

    def test_status_requires_the_selector_arm_format_and_actual_drop_in(self):
        trial.install(self.files)
        armed = self.fs.armed.read_bytes()
        self.fs.armed.write_bytes(armed.replace(b"\n", b"\r\n"))
        with self.assertRaisesRegex(ValueError, "启用记录"):
            self.status()
        self.fs.armed.write_bytes(armed)
        self.fs.state.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "权限"):
            self.status()
        self.fs.state.chmod(0o700)
        trial.DROP.write_bytes(b"# changed after daemon-reload\n")
        with self.assertRaisesRegex(ValueError, "现有文件"):
            self.status()


if __name__ == "__main__":
    unittest.main()
