# SPDX-License-Identifier: LGPL-2.1-or-later
"""Run the patched driver's boot_probe against an in-process simulated bus."""

import argparse
import json
import re
import shlex
import subprocess
import tempfile
from pathlib import Path


def extracted_probe(driver):
    # The pinned source puts a function's final brace alone in column zero.
    # Match a definition, never its separate forward declaration.
    source = driver / (driver.name + ".c")
    text = source.read_text()

    def definition(name, result, error_parameter):
        signature = re.compile(
            rf"^static {result}\n(?P<prefix>\w+)_{name} "
            rf"\((?P<device>\w+) \*self{error_parameter}\)\n\{{\n.*?^\}}$",
            re.MULTILINE | re.DOTALL,
        )
        matches = list(signature.finditer(text))
        if len(matches) != 1:
            raise ValueError(
                f"Expected one {name} definition in {source}, got {len(matches)}"
            )
        return matches[0]

    error_parameter = r",\s*GError\s+\*\*error"
    boot = definition("boot_probe", "gboolean", error_parameter)
    cancel = definition("action_check_cancelled", "gboolean", error_parameter)
    cleanup = definition("session_deactivate", "void", "")
    body = boot.group()
    (bus,) = re.findall(r"^  (\w+) bus = \{", body, re.MULTILINE)
    (timeout,) = set(re.findall(r"\b\w+_BOOT_TIMEOUT_USEC\b", body))
    (timeout_define,) = re.findall(
        rf"^#define\s+{timeout}\s+[^\n]+",
        source.with_suffix(".h").read_text(),
        re.MULTILINE,
    )
    prefix = boot["prefix"]
    helpers = (
        "irq_drain",
        "reset_pulse",
        "irq_wait",
        "cmd_no_ack",
        "irq_poll_set_fd",
        "listener_free",
        "tls_free",
    )
    aliases = [f"#define {prefix}_{name} fake_{name}" for name in helpers]
    lines = [
        f"typedef FakeDevice {boot['device']};",
        f"typedef FakeBus {bus};",
        timeout_define,
        *aliases,
        f"#define RUN_BOOT_PROBE {prefix}_boot_probe",
        f"#define RUN_SESSION_DEACTIVATE {prefix}_session_deactivate",
    ]
    for match in (cancel, boot, cleanup):
        start_line = 1 + text.count("\n", 0, match.start())
        lines.extend((f"#line {start_line} {json.dumps(str(source))}", match.group()))
    return "\n".join([*lines, ""])


def pkg_config(option, *packages):
    return shlex.split(
        subprocess.check_output(["pkg-config", option, *packages], text=True)
    )


def run_cases(binary, mode):
    cases = subprocess.check_output([binary, "--list"], text=True).splitlines()
    if (
        not cases
        or any(not case.strip() for case in cases)
        or len(cases) != len(set(cases))
    ):
        raise ValueError(
            "The boot_probe test list must be nonempty and have distinct case names"
        )

    # Cover every field check and the separate IRQ exit with a failing normal command.
    fallback_cases = (
        "ack-inner-short",
        "ack-checksum",
        "ack-command",
        "ack-echo",
        "ack-status",
        "irq-falls-between-ack-and-version",
        "version-inner-short",
        "version-checksum",
        "version-command",
    )
    runs = [(case,) for case in cases]
    runs.extend((case, "--fail-d5") for case in fallback_cases)
    for case in runs:
        subprocess.run([binary, mode, *case], check=True, cwd=binary.parent, timeout=10)
    print(
        f"Patched boot_probe ({mode}) passed {len(cases)} offline cases and "
        f"{len(fallback_cases)} fallback-error cases, each including a second activation."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "driver", type=Path, help="patched src/libfprint/drivers/<driver> directory"
    )
    parser.add_argument(
        "build", type=Path, help="existing isolated build directory for scratch files"
    )
    args = parser.parse_args()
    driver = args.driver.resolve(strict=True)
    source = Path(__file__).resolve().with_suffix(".c")
    wire = driver.parents[1] / "lib/goodix/common/goodix-wire.c"
    wrappers = (
        "write",
        "ioctl",
        "clock_gettime",
        "g_get_real_time",
        "g_usleep",
        "g_file_get_contents",
        "gpiod_line_request_get_value",
    )
    with tempfile.TemporaryDirectory(
        prefix="boot-probe-test-", dir=args.build.resolve(strict=True)
    ) as scratch:
        directory = Path(scratch)
        (directory / "real-boot-probe.inc").write_text(extracted_probe(driver))
        compiler_args = [
            "-std=gnu11",
            "-O1",
            "-g",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-fno-omit-frame-pointer",
            "-fsanitize=address,undefined",
            "-fno-sanitize-recover=all",
            "-I",
            driver,
            "-I",
            directory,
            *pkg_config("--cflags", "gio-2.0", "libgpiod"),
            source,
            wire,
            *(f"-Wl,--wrap={name}" for name in wrappers),
            *pkg_config("--libs", "gio-2.0"),
        ]
        phases = ("-DMRGF_VERSION_PHASES",)
        counters = (*phases, "-DMRGF_POV_COUNTERS")
        for mode, defines in (
            ("default", ()),
            ("version-phases", phases),
            ("pov-counters", counters),
            ("ack-flags", (*counters, "-DMRGF_ACK_FLAGS")),
        ):
            binary = directory / f"test-{mode}"
            subprocess.run(["cc", *defines, *compiler_args, "-o", binary], check=True)
            run_cases(binary, mode)


if __name__ == "__main__":
    main()
