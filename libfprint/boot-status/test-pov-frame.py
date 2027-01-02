# SPDX-License-Identifier: LGPL-2.1-or-later
"""Exercise synthetic image commands with the pinned driver and Chicago code."""

import argparse
import json
import re
import shlex
import subprocess
import tempfile
from pathlib import Path


def driver_decoder(driver):
    # Compile the real static function without the driver's device I/O.
    source = driver / (driver.name + ".c")
    text = source.read_text()
    header = source.with_suffix(".h").read_text()
    macros = []
    for name in ("SENSOR_WIDTH", "SENSOR_HEIGHT", "FRAME_BYTES", "FRAME_PIXELS"):
        (line,) = re.findall(rf"^#define +\w+_{name} +[^\n]+", header, re.MULTILINE)
        macros.append(line)
    (decoder,) = re.finditer(
        r"^static void\n(\w+_decode_12bpp_to_16bpp) \([^;{}]*\)\n\{\n.*?^\}$",
        text,
        re.MULTILINE | re.DOTALL,
    )
    start = 1 + text.count("\n", 0, decoder.start())
    return "\n".join(
        [
            *macros,
            f"#define DRIVER_FRAME_BYTES {macros[2].split()[1]}",
            f"#define DRIVER_FRAME_PIXELS {macros[3].split()[1]}",
            f"#define driver_decode {decoder[1]}",
            f"#line {start} {json.dumps(str(source))}",
            decoder.group(),
            "",
        ]
    )


def pkg_config(option):
    return shlex.split(
        subprocess.check_output(["pkg-config", option, "gio-2.0"], text=True)
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("driver", type=Path)
    parser.add_argument("build", type=Path)
    args = parser.parse_args()
    driver = args.driver.resolve(strict=True)
    goodix = driver.parents[1] / "lib/goodix"
    common = goodix / "common"
    chicago = goodix / "chicago"
    test = Path(__file__).resolve().with_suffix(".c")
    cc = [
        "cc",
        "-std=gnu11",
        "-Wall",
        "-Werror",
        "-O1",
        "-g",
        "-fno-omit-frame-pointer",
        "-fsanitize=address,undefined",
        "-fno-sanitize-recover=all",
        f"-I{common}",
        f"-I{chicago}",
        *pkg_config("--cflags"),
    ]
    with tempfile.TemporaryDirectory(dir=args.build.resolve(strict=True)) as scratch:
        path = Path(scratch)
        (path / "real-decoder.inc").write_text(driver_decoder(driver))
        obj = path / "test.o"
        binary = path / "test-pov-frame"
        subprocess.run(
            [*cc, "-Wextra", "-Wswitch-enum", f"-I{path}", "-c", test, "-o", obj],
            check=True,
        )
        sources = [common / f"goodix-{name}.c" for name in ("crc", "image", "wire")]
        sources.extend(sorted(chicago.glob("*.c")))
        subprocess.run(
            [*cc, obj, *sources, *pkg_config("--libs"), "-lm", "-o", binary], check=True
        )
        subprocess.run([binary], check=True, cwd=path, timeout=30)


if __name__ == "__main__":
    main()
