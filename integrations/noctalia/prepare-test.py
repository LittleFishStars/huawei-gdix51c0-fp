"""Link the keyboard fixture separately, reusing the production UI objects."""

import os
import shlex
import subprocess
from pathlib import Path

root = Path(__file__).parent.resolve()
os.chdir(root / "build")
cmds = subprocess.check_output(
    ["ninja", "-t", "commands", "noctalia-greeter"], text=True
).splitlines()
compile_cmd = next(
    shlex.split(c) for c in cmds if c.endswith(" -c ../src/src/main.cpp")
)
link_cmd = shlex.split(cmds[-1])
assert link_cmd[1:3] == ["-o", "noctalia-greeter"]
subprocess.run(
    compile_cmd[: compile_cmd.index("-MD")]
    + ["-o", "input-test.o", "-c", "../input-test.cpp"],
    check=True,
)
link_cmd[2] = "input-test"
link_cmd[link_cmd.index("noctalia-greeter.p/src_main.cpp.o")] = "input-test.o"
subprocess.run(link_cmd + ["-Wl,--wrap=wl_display_dispatch_pending"], check=True)
subprocess.run(["strip", "-o", "release-greeter", "noctalia-greeter"], check=True)
