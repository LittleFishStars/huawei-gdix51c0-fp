# SPDX-License-Identifier: LGPL-2.1-or-later
"""Exercise install, status and disable on disk with an offline systemd view."""

import fcntl
import hashlib
import importlib.util
import io
import os
import stat
import sys
import tempfile
import unittest
import zipfile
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


def show(*profiles, merged=False):
    # Same vendor settings as the host, followed by the trial when loaded.
    drops = [
        trial.V3.drop.parent / f
        for f in ("50-huawei-mrgf.conf", "70-mrgf-fp-status.conf")
    ]
    dirs = ["mrgf-fp-status"]
    writable = ["/sys/devices", "-/opt/mrgf-fp-status/runs"]
    envs = [f"{LEGACY} (ignore_errors=yes)"]
    commands = [exec_value(f"{TIMEOUT} {OLD_SELECTOR}")]
    for profile in profiles:
        drops.append(profile.drop)
        dirs.append(profile.name)
        writable.append(f"-{profile.state}/slot")
        envs.append(f"{profile.entry} (ignore_errors=yes)")
        flag = " --version-phases" if profile is trial.PHASES else ""
        if profile is trial.RETRY:
            flag = " --retry-empty"
        elif profile is trial.COUNTERS:
            flag = " --pov-counters"
        elif profile is trial.ACK_FLAGS:
            flag = " --ack-flags"
        elif profile is trial.EARLY:
            flag = " --ack-early"
        commands += [
            exec_value(f"/usr/bin/rm -f -- {profile.entry}"),
            exec_value(f"{TIMEOUT} {profile.base}/select.sh{flag}"),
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


class ManagedFixture(unittest.TestCase):
    profile = trial.V3
    fixture = selector.Selection

    def setUp(self):
        # Reuse the selector's synthetic machine, journal, clock and installed script text.
        fs = self.fs = self.fixture()
        self.addCleanup(fs.doCleanups)
        fs.setUp()
        self.files = {
            "library.env": fs.env.read_bytes(),
            "select.sh": fs.script.read_bytes(),
            self.profile.drop.name: (HERE / self.profile.drop.name).read_bytes(),
            "report.py": b"# synthetic report\n",
        }
        if self.profile.digest is not None:
            self.files[trial.LIB] = fs.library.read_bytes()
        self.files["checksums"] = trial.manifest(self.profile, self.files)
        fs.base.rename(fs.root / "source")
        fs.state.rename(fs.root / "fixture-state")
        fs.boot.write_text(selector.INITIAL + "\n")
        drop = fs.root / "fprintd.service.d" / self.profile.drop.name
        drop.parent.mkdir()
        self.enterContext(
            patch.multiple(
                self.profile, base=fs.base, state=fs.state, entry=fs.entry, drop=drop
            )
        )
        self.enterContext(
            patch.multiple(
                trial,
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
        self.view = show()

    def systemctl(self, program, action, *args):
        self.assertEqual(program, "/usr/bin/systemctl")
        if action == "daemon-reload":
            self.assertEqual(args, ())
            self.view = show(self.profile) if self.profile.drop.exists() else show()
            return ""
        self.assertEqual((action, args[-1]), ("show", trial.UNIT))
        fields = args[0].removeprefix("--property=").split(",")
        return "\n".join(
            line for line in self.view.splitlines() if line.partition("=")[0] in fields
        )

    def status(self):
        self.output.seek(0)
        self.output.truncate()
        trial.status(self.profile, self.files)
        return self.output.getvalue()

    def install(self):
        trial.install(self.profile, self.files)

    def disable(self):
        trial.disable(self.profile, self.files)


class Management(ManagedFixture):
    def test_payload_then_reload_then_atomic_arm(self):
        fs = self.fs
        self.assertIn("未安装", self.status())
        events = []
        link = os.link

        def verify(directories):
            if directories == [trial.NORMAL]:
                return
            self.assertEqual(directories, [self.profile.base, trial.NORMAL])
            for name, data in self.files.items():
                self.assertEqual((fs.base / name).read_bytes(), data)
            self.assertFalse(self.profile.drop.exists())
            events.append("payload")

        def systemctl(program, action, *args):
            self.assertEqual(
                self.profile.drop.read_bytes(), self.files[self.profile.drop.name]
            )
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
            if dst == self.profile.drop:
                events.append("drop")
            if dst == fs.armed:
                events.append("armed")
                fs.skipped()  # complete record now visible, manager still owns the directory lock

        self.resolve.side_effect = verify
        self.run.side_effect = systemctl
        with patch.object(os, "link", publish):
            self.install()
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
            self.install()
        self.assertFalse(self.profile.drop.exists())
        self.assertFalse(fs.armed.exists())
        files = {p: p.stat().st_ino for p in fs.base.iterdir()}
        self.resolve.side_effect = None
        self.run.side_effect = InterruptedError("daemon-reload")
        with self.assertRaises(InterruptedError):
            self.install()
        files[self.profile.drop] = self.profile.drop.stat().st_ino
        self.run.side_effect = [
            "",
            show(),
        ]  # reload returned, effective unit still wrong
        with self.assertRaises(ValueError):
            self.install()
        self.assertFalse(fs.armed.exists())
        self.run.side_effect = self.systemctl
        self.assertIn("尚未启用", self.status())
        fs.skipped()
        self.install()
        self.assertEqual(fs.env.stat().st_ino, env_inode)
        self.assertEqual({p: p.stat().st_ino for p in files}, files)
        self.assertIn("已就绪", self.status())

    def test_foreign_payload_or_drop_survives_install(self):
        self.fs.base.mkdir(mode=0o755)
        self.fs.base.chmod(0o755)
        for path, mode in ((self.profile.drop, 0o644), (self.fs.library, 0o755)):
            with self.subTest(path=path):
                path.write_bytes(b"existing\n")
                path.chmod(mode)
                with self.assertRaisesRegex(ValueError, "现有文件"):
                    self.install()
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
            first = pool.submit(self.install)
            self.assertTrue(held.wait(5), "first installer did not reach reload")
            fs.boot.write_text(selector.BOOT + "\n")
            second = pool.submit(self.install)
            first.result(timeout=6)
            second.result(timeout=6)
        record = f"{selector.INITIAL}\n{selector.DEADLINE}\n"
        self.assertEqual(fs.armed.read_text(), record)
        self.now.return_value = selector.DEADLINE + 1
        self.install()
        self.assertEqual(fs.armed.read_text(), record)
        self.assertIn("已过期", self.status())

    def test_used_and_disabled_keep_receipt_and_stop_future_activations(self):
        fs = self.fs
        self.install()
        fs.boot.write_text(selector.BOOT + "\n")
        fs.select()
        self.assertEqual(fs.entry.readlink(), fs.env)
        report_flag = (
            "--selected-phases" if self.profile is trial.PHASES else "--selected"
        )
        self.assertIn(f"{fs.base}/report.py {report_flag}。", self.status())
        self.install()
        self.assertIn("已占用", self.status())
        self.disable()
        self.assertFalse(os.path.lexists(fs.entry))
        self.install()
        fs.select()
        self.assertFalse(os.path.lexists(fs.entry))
        self.assertFalse(self.profile.drop.exists())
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
        self.install()
        fs.boot.write_text(selector.BOOT + "\n")
        fs.entry.symlink_to(fs.env)
        self.run.side_effect = InterruptedError("daemon-reload")
        with self.assertRaises(InterruptedError):
            self.disable()
        self.assertEqual((fs.state / "disabled").read_bytes(), b"disabled\n")
        self.assertFalse(self.profile.drop.exists())
        self.assertFalse(os.path.lexists(fs.entry))
        fs.skipped()  # old effective unit still invokes the selector on this boot
        self.run.side_effect = self.systemctl
        with self.assertRaisesRegex(ValueError, "disable"):
            self.status()
        self.disable()
        self.install()  # disabled is the only terminal marker on this unused slot
        self.assertFalse(self.profile.drop.exists())
        self.assertIn("已撤销", self.status())
        self.assertTrue(fs.armed.is_file())

    def test_disable_marks_before_foreign_drop_and_preserves_other_link(self):
        fs = self.fs
        self.install()
        foreign = fs.root / "other.env"
        foreign.write_text("OTHER=1\n")
        fs.entry.symlink_to(foreign)
        self.profile.drop.write_text("# third-party drop-in\n")
        with self.assertRaises(ValueError):
            self.disable()
        self.assertTrue((fs.state / "disabled").is_file())
        self.assertEqual(fs.entry.readlink(), foreign)
        self.assertEqual(self.profile.drop.read_text(), "# third-party drop-in\n")

    def test_status_checks_effective_order_in_both_systemctl_formats(self):
        self.install()
        for merged in (False, True):
            with self.subTest(merged=merged):
                self.view = show(self.profile, merged=merged)
                self.assertIn("已就绪", self.status())
                loaded = trial.loaded()
                envs, pre = loaded["EnvironmentFiles"], loaded["ExecStartPre"]
                self.assertLess(envs.index(LEGACY), envs.index(str(self.profile.entry)))
                self.assertLess(pre.index(OLD_SELECTOR), pre.index("/usr/bin/rm"))
                self.assertLess(
                    pre.index("/usr/bin/rm"),
                    pre.index(str(self.profile.base / "select.sh")),
                )
        normal = show(self.profile)
        cleanup = exec_value(f"/usr/bin/rm -f -- {self.profile.entry}")
        flag = " --version-phases" if self.profile is trial.PHASES else ""
        select = exec_value(f"{TIMEOUT} {self.profile.base}/select.sh{flag}")
        for stale in (
            show(),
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
        self.install()
        armed = self.fs.armed.read_bytes()
        self.fs.armed.write_bytes(armed.replace(b"\n", b"\r\n"))
        with self.assertRaisesRegex(ValueError, "启用记录"):
            self.status()
        self.fs.armed.write_bytes(armed)
        self.fs.state.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "权限"):
            self.status()
        self.fs.state.chmod(0o700)
        self.profile.drop.write_bytes(b"# changed after daemon-reload\n")
        with self.assertRaisesRegex(ValueError, "现有文件"):
            self.status()


class PhaseManagement(Management):
    profile = trial.PHASES
    fixture = selector.PhaseSelection

    def test_loaded_unit_with_legacy_and_v3_in_both_formats(self):
        self.install()
        for merged in (False, True):
            self.view = show(self.profile, trial.V3, merged=merged)
            self.assertIn("已就绪", self.status())
            # The shipped v3 manager checks this suffix; its selector runs last.
            props = trial.loaded()
            self.assertTrue(
                props["EnvironmentFiles"].endswith(
                    f"{trial.V3.entry} (ignore_errors=yes)"
                )
            )
            self.assertLess(
                props["ExecStartPre"].index(str(self.profile.base)),
                props["ExecStartPre"].index(str(trial.V3.base)),
            )
            trial.check_loaded(trial.V3)

        normal = show(self.profile, trial.V3)
        env = f"EnvironmentFiles={trial.V3.entry} (ignore_errors=yes)"
        own = f"EnvironmentFiles={self.profile.entry} (ignore_errors=yes)"
        foreign = "EnvironmentFiles=/other (ignore_errors=yes)"
        legacy_drop = trial.V3.drop.with_name("70-mrgf-fp-status.conf")
        for stale in (
            show(trial.V3, self.profile),
            show(self.profile) + "\n" + env,  # orphaned optional environment
            normal.replace(env, ""),
            normal.replace(env, env.replace("yes", "no")),
            normal.replace(env, f"{foreign}\n{env}"),
            normal + "\n" + foreign,
            normal.replace(own, env + "\n" + own),
            normal.replace(
                own, own.replace("EnvironmentFiles=/", "EnvironmentFiles=/alias/")
            ),
            normal.replace(" --version-phases ;", " ;"),
            normal.replace(
                f"{trial.V3.base}/select.sh ; ignore_errors=yes",
                f"{trial.V3.base}/select.sh ; ignore_errors=no",
            ),
            normal.replace(
                f"{legacy_drop} {self.profile.drop}",
                f"{self.profile.drop} {legacy_drop}",
            ),
            normal.replace(f"-{trial.V3.state}/slot", ""),
            normal.replace(
                f" {trial.V3.name}\nRuntimeDirectoryMode", "\nRuntimeDirectoryMode"
            ),
        ):
            with self.subTest(stale=stale):
                self.view = stale
                with self.assertRaises(ValueError):
                    self.status()


class RetryManagement(unittest.TestCase):
    def setUp(self):
        fs = self.fs = selector.RetrySelection()
        self.addCleanup(fs.doCleanups)
        fs.setUp()
        drops = fs.root / "fprintd.service.d"
        drops.mkdir()
        retry, phases = trial.RETRY, trial.PHASES
        self.files = {
            "library.env": fs.env.read_bytes(),
            "select.sh": fs.script.read_bytes(),
            retry.drop.name: (HERE / retry.drop.name).read_bytes(),
            "report.py": b"# isolated retry\n",
        }
        self.files["checksums"] = trial.manifest(retry, self.files)
        self.enterContext(
            patch.multiple(
                retry,
                base=fs.base,
                state=fs.state,
                drop=drops / retry.drop.name,
                entry=fs.entry,
            )
        )
        self.enterContext(
            patch.multiple(
                phases,
                base=fs.phase_base,
                state=fs.phase_state,
                drop=drops / phases.drop.name,
                entry=fs.phase_run / "trial.env",
                digest=hashlib.sha256(fs.library.read_bytes()).hexdigest(),
            )
        )
        for path in (
            phases.drop,
            phases.base / phases.drop.name,
            phases.base / "library.env",
        ):
            data = (
                self.files["library.env"]
                if path.name == "library.env"
                else (HERE / phases.drop.name).read_bytes()
            )
            path.write_bytes(data)
            path.chmod(0o644)
        fs.base.rename(fs.root / "payload")
        fs.state.rename(fs.root / "uninstalled")
        fs.boot.write_text(selector.INITIAL + "\n")
        self.enterContext(
            patch.multiple(
                trial, MODEL=fs.model, BOOT=fs.boot, NORMAL=fs.root / "normal"
            )
        )
        self.resolve = self.enterContext(patch.object(trial, "check_resolution"))
        self.evidence = self.enterContext(
            patch.object(
                trial,
                "verified_empty_boot",
                return_value=(selector.INITIAL.replace("-", ""), "e" * 32),
            )
        )
        self.clock = self.enterContext(
            patch.object(trial.time, "time", return_value=selector.NOW)
        )
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.view = show(phases, trial.V3)
        self.run = self.enterContext(
            patch.object(trial, "run", side_effect=self.systemctl)
        )

    def systemctl(self, program, action, *args):
        self.assertEqual(program, "/usr/bin/systemctl")
        if action == "daemon-reload":
            profiles = [trial.PHASES, trial.V3]
            if trial.RETRY.drop.exists():
                profiles.insert(0, trial.RETRY)
            self.view = show(*profiles)
            return ""
        self.assertEqual(action, "show")
        return self.view

    def action(self, fn):
        self.output.seek(0)
        self.output.truncate()
        fn(trial.RETRY, self.files)
        return self.output.getvalue()

    def snapshot(self):
        fs = self.fs
        snapshots = fs.root / "snapshots"
        root = snapshots / "12/snapshot"
        machine = fs.root / "machine-id"
        machine.write_text("a" * 32 + "\n")
        self.enterContext(patch.multiple(trial, SNAPSHOTS=snapshots, MACHINE=machine))
        (root / "etc").mkdir(parents=True)
        (root / "etc/machine-id").write_bytes(machine.read_bytes())
        self.archived = root / "var/lib" / trial.PHASES.name / "slot/used"
        self.archived.mkdir(parents=True, mode=0o700)
        for p in fs.phase_used.iterdir():
            copy = self.archived / p.name
            copy.write_bytes(p.read_bytes())
            copy.chmod(0o600)
        self.logs = root / "var/log/journal" / ("a" * 32)
        self.logs.mkdir(parents=True)
        for name in ("system.journal", "system@abc-123.journal", "user-1000.journal"):
            (self.logs / name).touch(mode=0o640)
        self.readonly = "ro=true\n"

        def system(program, *args):
            if program == "/usr/bin/btrfs":
                self.assertEqual(
                    args, ("property", "get", "-t", "subvol", str(root), "ro")
                )
                return self.readonly
            return self.systemctl(program, *args)

        self.run.side_effect = system
        return root

    def test_snapshot_source_uses_only_system_files_and_is_not_needed_at_boot(self):
        root = self.snapshot()
        trial.install(trial.RETRY, self.files, snapshot="12")
        self.evidence.assert_called_once_with(
            [self.logs / "system.journal", self.logs / "system@abc-123.journal"]
        )
        self.assertIn("已就绪", self.output.getvalue())
        root.rename(root.with_name("retired"))
        self.assertIn("已就绪", self.action(trial.status))
        self.fs.boot.write_text(selector.BOOT + "\n")
        self.assertEqual(
            self.fs.select(), b"mrgf-fp-retry-empty environment published\n"
        )
        self.assertIn("已撤销", self.action(trial.disable))

    def test_snapshot_requires_trusted_machine_receipt_and_files_before_writes(self):
        root = self.snapshot()

        def rejected(number="12"):
            with self.assertRaises((ValueError, FileNotFoundError)):
                trial.install(trial.RETRY, self.files, snapshot=number)
            self.assertFalse(self.fs.state.exists())
            self.assertFalse(self.fs.base.exists())
            self.assertFalse(trial.RETRY.drop.exists())

        for value in ("0", "-2", "../12", "/", "12/..", "012", "13"):
            rejected(value)
        self.readonly = "ro=false\n"
        rejected()
        self.readonly = "ro=true\n"
        for p in (
            root / "etc/machine-id",
            self.archived / "boot",
            self.archived / "invocation",
        ):
            original = p.read_bytes()
            p.write_bytes(b"b" + original[1:])
            rejected()
            p.write_bytes(original)
        for path in (
            root,
            root / "var/log",
            self.logs / "system.journal",
            self.logs / "system@abc-123.journal",
        ):
            saved = path.with_name(path.name + ".bak")
            path.rename(saved)
            if path.name == "system.journal":
                rejected()
            path.symlink_to(saved)
            rejected()
            path.unlink()
            saved.rename(path)
        self.evidence.assert_not_called()
        self.evidence.side_effect = ValueError("no matching history")
        rejected()
        self.evidence.assert_called_once()

    def test_no_publication_before_verified_empty_source(self):
        fs = self.fs
        self.evidence.side_effect = ValueError("missing history")
        with self.assertRaisesRegex(ValueError, "missing history"):
            self.action(trial.install)
        self.evidence.side_effect = None
        self.evidence.return_value = (selector.INITIAL.replace("-", ""), "d" * 32)
        with self.assertRaisesRegex(ValueError, "不一致"):
            self.action(trial.install)
        self.assertFalse(fs.state.exists())
        self.assertFalse(fs.base.exists())
        self.assertFalse(trial.RETRY.drop.exists())

    def test_missing_or_changed_dependencies_are_preserved(self):
        fs = self.fs
        for path in (
            fs.phase_used / "boot",
            fs.phase_used / "invocation",
            fs.library,
            fs.phase_base / "library.env",
            trial.PHASES.drop,
        ):
            with self.subTest(path=path):
                original = path.read_bytes()
                path.write_bytes(original + b"altered")
                with self.assertRaises(ValueError):
                    self.action(trial.install)
                self.assertEqual(path.read_bytes(), original + b"altered")
                path.write_bytes(original)
        (fs.phase_state / "disabled").touch()
        with self.assertRaises(ValueError):
            self.action(trial.install)
        self.evidence.assert_not_called()
        self.assertFalse(fs.state.exists())

    def test_install_preserves_parent_and_one_independent_slot(self):
        fs = self.fs
        original = {p: p.read_bytes() for p in fs.phase_used.iterdir()}
        self.assertIn("已就绪", self.action(trial.install))
        self.assertEqual(self.resolve.call_args.args[0], [fs.phase_base, trial.NORMAL])
        self.assertFalse((fs.base / trial.LIB).exists())
        saved = fs.armed.read_bytes()
        for p, data in original.items():
            dest = fs.state / f"source-{p.name}"
            self.assertEqual(dest.read_bytes(), data)
            self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o600)
        fs.select()
        self.assertFalse(fs.used.exists())
        self.clock.return_value += 30
        fs.boot.write_text(selector.BOOT + "\n")
        self.assertIn("已就绪", self.action(trial.install))
        self.assertEqual(fs.armed.read_bytes(), saved)
        self.assertEqual(fs.select(), b"mrgf-fp-retry-empty environment published\n")
        self.assertEqual(fs.entry.readlink(), fs.env)
        self.assertIn("--selected-retry", self.action(trial.status))
        self.evidence.side_effect = AssertionError("used slot should never rearm")
        self.assertIn("已占用", self.action(trial.install))
        self.assertIn("已撤销", self.action(trial.disable))
        self.assertIn("已撤销", self.action(trial.install))
        self.assertFalse(fs.entry.is_symlink())
        self.assertFalse(trial.RETRY.drop.exists())
        self.assertTrue(trial.PHASES.drop.is_file())
        self.assertEqual((fs.used / "boot").read_text(), selector.BOOT + "\n")
        self.assertEqual(original, {p: p.read_bytes() for p in fs.phase_used.iterdir()})

    def test_status_and_install_reject_record_drift(self):
        self.action(trial.install)
        marker = self.fs.state / "source-invocation"
        marker.write_text("a" * 32 + "\n")
        for fn in (trial.status, trial.install):
            with self.assertRaises(ValueError):
                self.action(fn)
        self.assertEqual(marker.read_text(), "a" * 32 + "\n")

    def test_ready_status_requires_the_same_private_slot_as_the_selector(self):
        self.action(trial.install)
        self.fs.slot.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "权限"):
            self.action(trial.status)
        self.fs.boot.write_text(selector.BOOT + "\n")
        self.fs.skipped()
        self.fs.slot.chmod(0o700)
        self.evidence.side_effect = AssertionError("status does not need old journals")
        self.assertIn("已就绪", self.action(trial.status))

    def test_interrupted_reload_rechecks_complete_deployment_before_arming(self):
        self.run.side_effect = [self.view, InterruptedError("daemon-reload")]
        with self.assertRaises(InterruptedError):
            self.action(trial.install)
        inode = trial.RETRY.drop.stat().st_ino
        self.assertFalse(self.fs.armed.exists())
        self.view = self.view.replace("NeedDaemonReload=no", "NeedDaemonReload=yes")
        self.run.side_effect = self.systemctl
        self.assertIn("已就绪", self.action(trial.install))
        self.assertEqual(inode, trial.RETRY.drop.stat().st_ino)
        self.assertEqual(self.evidence.call_count, 2)

    def test_stale_or_missing_parent_is_not_an_interrupted_install(self):
        for stale in (
            show(trial.V3),
            self.view.replace("NeedDaemonReload=no", "NeedDaemonReload=yes"),
        ):
            self.view = stale
            with self.assertRaises(ValueError):
                self.action(trial.install)
        self.assertFalse(self.fs.state.exists())
        self.assertFalse(trial.RETRY.drop.exists())
        trial.RETRY.drop.write_bytes(self.files[trial.RETRY.drop.name])
        trial.RETRY.drop.chmod(0o644)
        with self.assertRaises(ValueError):
            self.action(trial.install)
        self.assertFalse(self.fs.state.exists())

    def test_merged_unit_keeps_old_managers_compatible(self):
        self.action(trial.install)
        for merged in (True, False):
            self.view = show(trial.RETRY, trial.PHASES, trial.V3, merged=merged)
            for profile in (trial.RETRY, trial.PHASES, trial.V3):
                trial.check_loaded(profile)
            self.assertIn("已就绪", self.action(trial.status))
        for stale in (
            show(trial.PHASES, trial.RETRY, trial.V3),
            show(trial.RETRY, trial.V3),
            self.view.replace(" --retry-empty", ""),
            self.view + "\nEnvironmentFiles=/other (ignore_errors=yes)",
        ):
            self.view = stale
            with self.assertRaises(ValueError):
                self.action(trial.status)


class CountersManagement(ManagedFixture):
    profile = trial.COUNTERS
    fixture = selector.CountersSelection
    report_flag = "--selected-counters"

    def setUp(self):
        super().setUp()
        fs = self.fs
        self.enterContext(patch.object(trial, "LEGACY_ENTRY", fs.old))
        self.enterContext(
            patch.object(
                trial, "verified_empty_boot", side_effect=AssertionError("old journal")
            )
        )
        fs.v3_claim(selector.INITIAL.replace("1", "5"))
        predecessors = (
            (trial.RETRY, fs.root / "retry-base", fs.retry_state, fs.retry_run),
            (trial.PHASES, fs.phase_base, fs.phase_state, fs.phase_run),
            (trial.V3, fs.v3_base, fs.v3_state, fs.v3_run),
        )
        if self.profile in (trial.ACK_FLAGS, trial.EARLY):
            predecessors = (
                (trial.COUNTERS, fs.counters_base, fs.counters_state, fs.counters_run),
                *predecessors,
            )
        if self.profile is trial.EARLY:
            predecessors = (
                (trial.ACK_FLAGS, fs.ack_base, fs.ack_state, fs.ack_run),
                *predecessors,
            )
        self.older = tuple(older for older, *_ in predecessors)
        for older, base, state, runtime in predecessors:
            self.enterContext(
                patch.multiple(
                    older,
                    base=base,
                    state=state,
                    drop=self.profile.drop.parent / older.drop.name,
                    entry=runtime / "trial.env",
                )
            )
            if older is not trial.ACK_FLAGS:
                base.mkdir()
            for path in (older.drop, base / older.drop.name):
                path.write_bytes((HERE / older.drop.name).read_bytes())
                path.chmod(0o644)
        self.view = show(*self.older)

    def systemctl(self, program, action, *args):
        if action == "daemon-reload":
            self.view = (
                show(self.profile, *self.older)
                if self.profile.drop.exists()
                else show(*self.older)
            )
            return ""
        return super().systemctl(program, action, *args)

    def test_once_then_fallback_and_revoke_preserve_all_earlier_receipts(self):
        fs = self.fs
        saved = {
            p: p.read_bytes()
            for older in self.older
            for p in (
                older.drop,
                *older.state.glob("source-*"),
                older.state / "slot/used/boot",
                older.state / "slot/used/invocation",
            )
        }
        self.install()
        for field in ("boot", "invocation"):
            marker = fs.state / f"source-{field}"
            predecessor = self.older[0].state / "slot/used" / field
            self.assertEqual(marker.read_bytes(), saved[predecessor])
            self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o600)
        library_owner = trial.ACK_FLAGS if self.profile is trial.EARLY else self.profile
        self.resolve.assert_called_with([library_owner.base, trial.NORMAL])
        self.assertIn("已就绪", self.status())
        first = fs.armed.read_bytes()
        self.now.return_value += 60
        self.install()
        self.assertEqual(first, fs.armed.read_bytes())
        fs.skipped()
        fs.boot.write_text(selector.BOOT + "\n")
        fs.select()
        self.assertEqual(fs.entry.readlink(), fs.env)
        self.assertIn(self.report_flag, self.status())
        fs.entry.unlink()
        fs.spent()
        self.disable()
        self.install()
        self.assertFalse(self.profile.drop.exists())
        self.assertIn("已撤销", self.status())
        self.assertTrue((fs.used / "boot").is_file())
        self.assertEqual(saved, {p: p.read_bytes() for p in saved})

    def test_pending_incomplete_or_busy_trials_prevent_install_before_writing(self):
        for entry in (self.fs.old, self.fs.entry):
            entry.symlink_to(self.fs.env)
            with self.assertRaisesRegex(ValueError, "临时实验环境"):
                self.install()
            self.assertTrue(entry.is_symlink())
            entry.unlink()
        for older in self.older:
            used = older.state / "slot/used"
            for path in (used, used / "invocation", older.state / "slot"):
                tmp = path.with_name(path.name + ".saved")
                path.rename(tmp)
                with self.assertRaises((ValueError, FileNotFoundError)):
                    self.install()
                tmp.rename(path)
            fd = os.open(older.state, os.O_DIRECTORY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaises(BlockingIOError):
                    self.install()
            finally:
                os.close(fd)
            older.entry.parent.mkdir(exist_ok=True)
            older.entry.symlink_to(self.fs.env)
            with self.assertRaisesRegex(ValueError, "临时环境"):
                self.install()
            older.entry.unlink()
        self.assertFalse(self.fs.state.exists())
        self.assertFalse(self.profile.drop.exists())
        self.run.assert_not_called()

    def test_source_drift_and_activation_before_prior_completion(self):
        fs = self.fs
        for field in ("boot", "invocation"):
            path = fs.retry_used / field
            expected = path.read_bytes()
            path.write_bytes((fs.phase_used / field).read_bytes())
            with self.assertRaisesRegex(ValueError, "独立"):
                self.install()
            path.write_bytes(expected)
        with self.assertRaisesRegex(ValueError, "只有零帧"):
            trial.install(self.profile, self.files, snapshot="1")
        self.assertFalse(fs.state.exists())
        self.install()
        for marker in (fs.retry_state / "source-boot", fs.state / "source-invocation"):
            original = marker.read_bytes()
            marker.write_bytes(b"changed\n")
            for action in (self.status, self.install):
                with self.assertRaises(ValueError):
                    action()
            marker.write_bytes(original)
        self.disable()
        fs.boot.write_text(selector.BOOT + "\n")
        fs.skipped()

    def test_interrupted_install_and_merged_systemd_order(self):
        self.run.side_effect = [self.view, InterruptedError("daemon-reload")]
        with self.assertRaises(InterruptedError):
            self.install()
        self.assertFalse(self.fs.armed.exists())
        self.run.side_effect = self.systemctl
        self.install()
        for merged in (False, True):
            self.view = show(self.profile, *self.older, merged=merged)
            for profile in (self.profile, *self.older):
                trial.check_loaded(profile)
            self.assertIn("已就绪", self.status())
        for stale in (
            show(*self.older),
            show(self.profile, trial.PHASES, trial.RETRY, trial.V3),
            self.view.replace(" --pov-counters", ""),
            self.view.replace(" --retry-empty", ""),
            self.view + "\nEnvironmentFiles=/other (ignore_errors=yes)",
        ):
            self.view = stale
            with self.assertRaises(ValueError):
                self.status()


class AckFlagsManagement(CountersManagement):
    profile = trial.ACK_FLAGS
    fixture = selector.AckFlagsSelection
    report_flag = "--selected-ack-flags"

    def test_accepts_the_deployed_72_revision_and_preserves_its_files(self):
        parent = trial.COUNTERS
        original_drop = parent.base / parent.drop.name
        installed = b"# earlier release\n" + original_drop.read_bytes()
        parent.drop.write_bytes(installed)
        with self.assertRaises(ValueError):
            self.install()
        self.assertFalse(self.fs.state.exists())
        self.assertEqual(parent.drop.read_bytes(), installed)
        original_drop.write_bytes(installed)
        (parent.base / "select.sh").write_bytes(b"# earlier selector\n")
        (parent.base / "report.py").write_bytes(b"# earlier report\n")
        saved = {
            p: (p.stat().st_ino, p.read_bytes())
            for p in (*parent.base.iterdir(), parent.drop)
        }
        self.install()
        self.assertIn("已就绪", self.status())
        self.disable()
        self.assertEqual(saved, {p: (p.stat().st_ino, p.read_bytes()) for p in saved})

    def test_counters_receipt_is_distinct_and_still_links_to_retry(self):
        fs = self.fs
        for field in ("boot", "invocation"):
            receipt = fs.counters_used / field
            original = receipt.read_bytes()
            for earlier in (fs.retry_used, fs.phase_used):
                with self.subTest(field=field, earlier=earlier):
                    receipt.write_bytes((earlier / field).read_bytes())
                    with self.assertRaisesRegex(ValueError, "独立"):
                        self.install()
            receipt.write_bytes(original)
        disabled = fs.counters_state / "disabled"
        fs.record(disabled, "disabled")
        with self.assertRaisesRegex(ValueError, "停用"):
            self.install()
        disabled.unlink()
        self.assertFalse(fs.state.exists())
        self.assertFalse(self.profile.drop.exists())
        self.install()
        for field in ("boot", "invocation"):
            for marker, other in (
                (fs.counters_state / f"source-{field}", fs.phase_used / field),
                (fs.state / f"source-{field}", fs.retry_used / field),
            ):
                original = marker.read_bytes()
                marker.write_bytes(other.read_bytes())
                for action in (self.status, self.install):
                    with self.assertRaises(ValueError):
                        action()
                self.assertEqual(marker.read_bytes(), other.read_bytes())
                marker.write_bytes(original)

    def test_checks_effective_72_before_writes_and_71_before_arming(self):
        previous = self.view
        for stale in (
            show(trial.RETRY, trial.PHASES, trial.V3),
            previous.replace(" --pov-counters ;", " ;"),
            previous.replace("NeedDaemonReload=no", "NeedDaemonReload=yes"),
        ):
            self.view = stale
            with self.assertRaises(ValueError):
                self.install()
            self.assertFalse(self.fs.state.exists())
            self.assertFalse(self.fs.base.exists())
            self.assertFalse(self.profile.drop.exists())
        normal = show(self.profile, *self.older)
        legacy = self.profile.drop.with_name("70-mrgf-fp-status.conf")
        self.view = previous

        def stale_after_reload(program, action, *args):
            if action == "daemon-reload":
                self.view = stale
                return ""
            return self.systemctl(program, action, *args)

        self.run.side_effect = stale_after_reload
        for stale in (
            normal.replace(
                f"{legacy} {self.profile.drop}", f"{self.profile.drop} {legacy}"
            ),
            show(trial.COUNTERS, self.profile, *self.older[1:]),
            normal.replace(" --ack-flags ;", " ;"),
            normal.replace(f"-{self.profile.state}/slot", ""),
        ):
            with self.assertRaises(ValueError):
                self.install()
            self.assertTrue(self.profile.drop.exists())
            self.assertFalse(self.fs.armed.exists())
        self.run.side_effect = self.systemctl
        self.install()
        self.assertIn("已就绪", self.status())

    def test_terminal_outcomes_survive_missing_parent_evidence(self):
        fs = self.fs
        self.install()
        fs.boot.write_text(selector.BOOT + "\n")
        fs.select()
        receipt = {p: p.read_bytes() for p in fs.used.iterdir()}
        (fs.counters_used / "invocation").unlink()
        self.install()
        self.assertIn(self.report_flag, self.status())
        self.disable()
        self.install()
        self.assertIn("已撤销", self.status())
        self.assertFalse(self.profile.drop.exists())
        self.assertFalse(os.path.lexists(fs.entry))
        self.assertEqual(receipt, {p: p.read_bytes() for p in fs.used.iterdir()})


class EarlyManagement(CountersManagement):
    profile = trial.EARLY
    fixture = selector.AckEarlySelection
    report_flag = "--selected-ack-early"

    def setUp(self):
        super().setUp()
        parent = trial.ACK_FLAGS
        digest = hashlib.sha256(self.fs.library.read_bytes()).hexdigest()
        self.enterContext(patch.object(parent, "digest", digest))
        for name, mode in (("report.py", 0o644), ("select.sh", 0o755)):
            path = parent.base / name
            path.write_bytes(b"# previous release\n")
            path.chmod(mode)
        self.write_parent_manifest()

    def write_parent_manifest(self):
        parent = trial.ACK_FLAGS
        files = {name: (parent.base / name).read_bytes() for name in parent.names}
        checksums = parent.base / "checksums"
        checksums.write_bytes(trial.manifest(parent, files))
        checksums.chmod(0o644)

    def test_only_controls_installed_and_71_untouched_through_revoke(self):
        parent = trial.ACK_FLAGS
        saved = {
            p: (p.stat().st_ino, p.read_bytes())
            for p in (*parent.base.iterdir(), parent.drop)
        }
        self.install()
        self.assertEqual({p.name for p in self.fs.base.iterdir()}, set(self.files))
        self.assertNotIn(trial.LIB, self.files)
        self.assertIn("已就绪", self.status())
        self.install()
        self.disable()
        self.disable()
        self.assertEqual(saved, {p: (p.stat().st_ino, p.read_bytes()) for p in saved})
        self.assertEqual(self.view, show(*self.older))
        self.assertTrue(self.fs.ack_used.is_dir())
        self.assertIn("已撤销", self.status())

    def test_borrowed_files_must_match_deployed_manifest_and_fixed_digest(self):
        parent = trial.ACK_FLAGS
        extra = parent.base / "unexpected"
        for installed in (False, True):
            if installed:
                self.install()
            actions = (self.status, self.install) if installed else (self.install,)
            for path in (*parent.base.iterdir(), parent.drop):
                with self.subTest(path=path):
                    data = path.read_bytes()
                    path.write_bytes(b"changed\n")
                    for action in actions:
                        with self.assertRaises(ValueError):
                            action()
                    path.write_bytes(data)
            for path in (parent.base, self.fs.library, parent.base / "select.sh"):
                path.chmod(0o775)
                for action in actions:
                    with self.assertRaises(ValueError):
                        action()
                path.chmod(0o755)
            extra.touch()
            for action in actions:
                with self.assertRaises(ValueError):
                    action()
            extra.unlink()
            for path in (self.fs.library, parent.base / "library.env"):
                data = path.read_bytes()
                path.write_bytes(b"changed\n")
                self.write_parent_manifest()
                for action in actions:
                    with self.assertRaises(ValueError):
                        action()
                path.write_bytes(data)
                self.write_parent_manifest()
            if not installed:
                self.assertFalse(self.fs.state.exists())
                self.assertFalse(self.profile.drop.exists())
        self.assertIn("已就绪", self.status())

    def test_missing_or_linked_71_files_stop_preflight(self):
        parent = trial.ACK_FLAGS
        saved = self.fs.root / "saved"
        for path in (*parent.base.iterdir(), parent.base, parent.drop):
            with self.subTest(path=path):
                path.rename(saved)
                with self.assertRaises((ValueError, FileNotFoundError)):
                    self.install()
                path.symlink_to(saved, target_is_directory=saved.is_dir())
                with self.assertRaises(ValueError):
                    self.install()
                path.unlink()
                saved.rename(path)
        self.assertFalse(self.fs.state.exists())
        self.assertFalse(self.fs.base.exists())
        self.assertFalse(self.profile.drop.exists())

    def test_resolution_and_loaded_order_required_before_arming_and_at_status(self):
        def resolve(directories):
            if directories != [trial.NORMAL]:
                self.assertEqual(directories, [trial.ACK_FLAGS.base, trial.NORMAL])
                raise ValueError("wrong library")

        self.resolve.side_effect = resolve
        with self.assertRaisesRegex(ValueError, "wrong library"):
            self.install()
        self.assertFalse(self.fs.state.exists())
        self.resolve.side_effect = None
        previous = self.view
        self.view = show(*self.older[1:])
        with self.assertRaises(ValueError):
            self.install()
        self.assertFalse(self.fs.state.exists())
        self.view = previous
        self.install()
        self.resolve.side_effect = resolve
        with self.assertRaisesRegex(ValueError, "wrong library"):
            self.status()
        self.resolve.side_effect = None
        normal = self.view
        for stale in (
            show(trial.ACK_FLAGS, self.profile, *self.older[1:]),
            normal.replace(" --ack-early ;", " ;"),
            normal.replace(" --ack-flags ;", " ;"),
            normal.replace(str(self.profile.drop.with_name("70-mrgf-fp-status.conf")), ""),
        ):
            self.view = stale
            with self.assertRaises(ValueError):
                self.status()

    def test_71_receipt_must_be_distinct_and_linked_to_72(self):
        fs = self.fs
        for field in ("boot", "invocation"):
            receipt = fs.ack_used / field
            original = receipt.read_bytes()
            for earlier in (fs.counters_used, fs.retry_used, fs.phase_used):
                receipt.write_bytes((earlier / field).read_bytes())
                with self.assertRaisesRegex(ValueError, "独立"):
                    self.install()
            receipt.write_bytes(original)
        self.assertFalse(fs.state.exists())
        self.install()
        for state in (fs.ack_state, fs.state):
            marker = state / "source-boot"
            original = marker.read_bytes()
            marker.write_bytes((fs.phase_used / "boot").read_bytes())
            for action in (self.status, self.install):
                with self.assertRaises(ValueError):
                    action()
            marker.write_bytes(original)

    def test_v3_must_be_terminal_and_71_must_remain_enabled(self):
        fs = self.fs
        used = fs.v3_state / "slot/used"
        used.rename(fs.root / "v3-claim")
        with self.assertRaises(ValueError):
            self.install()
        fs.record(fs.v3_state / "disabled", "disabled")
        fs.record(fs.ack_state / "disabled", "disabled")
        with self.assertRaisesRegex(ValueError, "停用"):
            self.install()
        self.assertFalse(fs.state.exists())
        (fs.ack_state / "disabled").unlink()
        self.install()
        self.assertIn("已就绪", self.status())

    def test_spent_trial_remains_reportable_after_71_library_is_gone(self):
        fs = self.fs
        self.install()
        fs.boot.write_text(selector.BOOT + "\n")
        fs.select()
        fs.library.unlink()
        self.install()
        self.assertIn(self.report_flag, self.status())
        invocation = fs.used / "invocation"
        saved = invocation.rename(fs.root / "saved")
        with self.assertRaises(FileNotFoundError):
            self.status()
        self.install()
        self.assertFalse(invocation.exists())
        saved.rename(invocation)
        self.disable()
        self.assertFalse(os.path.lexists(fs.entry))
        self.assertTrue(fs.used.is_dir())
        self.assertTrue(fs.ack_used.is_dir())


class Bundles(unittest.TestCase):
    def test_early_cli_has_only_controls_and_uses_71_library(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            out = Path(tmp) / "mrgf-ack-early.pyz"
            with patch.object(sys, "argv", [str(HERE / "trial.py"), "pack-early", str(out)]):
                trial.main()
            profile, files = trial.payload(out)
            self.assertIs(profile, trial.EARLY)
            self.assertEqual(profile.name, "mrgf-fp-ack-early")
            self.assertEqual(profile.drop.name, "71-mrgf-fp-ack-early.conf")
            self.assertNotIn(trial.LIB, files)
            self.assertEqual(files["library.env"], (HERE / "ack-early.env").read_bytes())
            self.assertEqual(files["library.env"], (HERE / "ack-flags.env").read_bytes())
            self.assertIn(b"/select.sh --ack-early", files[profile.drop.name])
            for name in ("install", "status", "disable"):
                with (
                    patch.object(sys, "argv", [str(out), name]),
                    patch.object(os, "geteuid", return_value=0),
                    patch.object(trial, name) as action,
                ):
                    trial.main()
                    action.assert_called_once_with(profile, files)
            with zipfile.ZipFile(out, "a") as archive:
                archive.writestr(trial.LIB, b"unexpected")
            with self.assertRaisesRegex(ValueError, "清单"):
                trial.payload(out)

    def test_boot_report_does_not_require_install_or_read_receipts(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            archive = Path(tmp) / "offline.pyz"
            trial.pack(trial.RETRY, None, archive)
            with (
                patch.dict(sys.modules, report=unittest.mock.Mock()),
                patch.object(os, "geteuid", return_value=1000),
                patch.object(
                    trial, "payload", side_effect=AssertionError("no installation")
                ),
            ):
                for args, boot in (([], "0"), (["--boot", "-2"], "-2")):
                    with patch.object(sys, "argv", [str(archive), "report", *args]):
                        trial.main()
                    sys.modules["report"].main.assert_called_with(["--boot", boot])

    def test_retry_zip_contains_only_control_files(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            out = Path(tmp) / "retry.pyz"
            with patch.object(
                sys, "argv", [str(HERE / "trial.py"), "pack-after-empty", str(out)]
            ):
                trial.main()
            profile, files = trial.payload(out)
            self.assertIs(profile, trial.RETRY)
            self.assertNotIn(trial.LIB, files)
            self.assertEqual(files["library.env"], (HERE / "phases.env").read_bytes())
            self.assertIn(b"/select.sh --retry-empty", files[profile.drop.name])
            with (
                patch.object(sys, "argv", [str(out), "install", "--snapshot", "12"]),
                patch.object(os, "geteuid", return_value=0),
                patch.object(trial, "install") as install,
            ):
                trial.main()
                install.assert_called_once_with(trial.RETRY, files, snapshot="12")
            with zipfile.ZipFile(out, "a") as z:
                z.writestr(trial.LIB, b"unexpected")
            with self.assertRaisesRegex(ValueError, "清单"):
                trial.payload(out)

    def test_cli_builds_and_dispatches_by_checked_package_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / trial.LIB
            for profile in (trial.V3, trial.PHASES, trial.COUNTERS, trial.ACK_FLAGS):
                self.enterContext(
                    patch.object(
                        profile,
                        "digest",
                        hashlib.sha256(profile.name.encode()).hexdigest(),
                    )
                )
            self.enterContext(redirect_stdout(io.StringIO()))
            for profile, other, flag in (
                (trial.V3, trial.PHASES, []),
                (trial.PHASES, trial.COUNTERS, ["--version-phases"]),
                (trial.COUNTERS, trial.ACK_FLAGS, ["--pov-counters"]),
                (trial.ACK_FLAGS, trial.V3, ["--ack-flags"]),
            ):
                # Give each archive the other profile's name, without a .pyz suffix.
                output = root / other.name
                args = [
                    str(HERE / "trial.py"),
                    "pack",
                    *flag,
                    str(library),
                    str(output),
                ]
                with patch.object(sys, "argv", args):
                    library.write_bytes(other.name.encode())
                    with self.assertRaisesRegex(ValueError, "SHA-256"):
                        trial.main()
                    self.assertFalse(output.exists())
                    library.write_bytes(profile.name.encode())
                    trial.main()
                chosen, files = trial.payload(output)
                self.assertIs(chosen, profile)
                self.assertEqual(files[trial.LIB], profile.name.encode())
                self.assertEqual(
                    files["library.env"].splitlines()[0],
                    f"LD_LIBRARY_PATH={profile.base}:{trial.NORMAL}".encode(),
                )
                self.assertIn(profile.drop.name, files)
                self.assertNotIn(other.drop.name, files)
                drop = files[profile.drop.name].decode().splitlines()
                self.assertIn(f"EnvironmentFile=-{profile.entry}", drop)
                self.assertIn(f"ExecStartPre=-/usr/bin/rm -f -- {profile.entry}", drop)
                argv = [f"ExecStartPre=-{TIMEOUT}", f"{profile.base}/select.sh", *flag]
                self.assertIn(" ".join(argv), drop)
                for name in ("install", "status", "disable"):
                    with (
                        patch.object(sys, "argv", [str(output), name]),
                        patch.object(os, "geteuid", return_value=0),
                        patch.object(trial, name) as action,
                    ):
                        trial.main()
                        action.assert_called_once_with(profile, files)

                with zipfile.ZipFile(output) as archive:
                    original = {name: archive.read(name) for name in archive.namelist()}
                swapped = {**original, trial.LIB: other.name.encode()}
                swapped["checksums"] = trial.manifest(profile, swapped)
                for changes in (
                    {"profile": other.name.encode()},
                    {"profile": b"unknown"},
                    swapped,
                    {"select.sh": b"changed"},
                ):
                    broken = root / "mixed"
                    with zipfile.ZipFile(broken, "w") as archive:
                        for name, data in (original | changes).items():
                            archive.writestr(name, data)
                    with self.assertRaises(ValueError):
                        trial.payload(broken)


if __name__ == "__main__":
    unittest.main()
