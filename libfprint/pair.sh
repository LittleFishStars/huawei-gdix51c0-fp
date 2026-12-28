#!/usr/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# One explicitly requested Linux pairing. Do not run from a package hook or fprintd.
set -euo pipefail
export PATH=/usr/bin
umask 077
if [[ $# != 1 || ( $1 != --replace-sensor-pairing && $1 != --check ) ]]; then
    printf '%s\n' '首次配对会改写传感器密钥，可能导致 Windows Hello 需要重新设置。' \
        '验证已有配对请运行 sudo ./pair.sh --check' \
        '确认接受影响后才运行 sudo ./pair.sh --replace-sensor-pairing' >&2
    exit 2
fi
[[ $EUID == 0 ]] || { echo '请用 sudo 运行。' >&2; exit 1; }
lib=/usr/lib/huawei-mrgf-fprint
if [[ -f /opt/huawei-mrgf-fprint/.managed ]]; then lib=/opt/huawei-mrgf-fprint; fi
state=/var/lib/fprint/gdix51c0.psk
[[ -x $lib/check-chip && -f $lib/libfprint-2.so.2 ]] || { echo '请先安装驱动。' >&2; exit 1; }
[[ -d /var/lib/fprint && -w /var/lib/fprint ]] || { echo '请先启动系统 fprintd。' >&2; exit 1; }
if [[ $1 == --replace-sensor-pairing && ( -e $state || -L $state ) ]]; then
    echo '已有本地配对文件，保留现有配对。' >&2
    exit 1
fi
[[ $(realpath /sys/bus/gpio/devices/gpiochip0) == */INTC1055:00/gpiochip0 ]] || exit 1
ulimit -c 0
env -i PATH=/usr/bin LC_ALL=C "$lib/check-chip"

open_sensor() {
    env -i PATH=/usr/bin LC_ALL=C LD_LIBRARY_PATH="$lib" /usr/bin/python3 -I -B - "$state" "$1" <<'PY'
import os
import stat
import sys
from pathlib import Path

import gi
gi.require_version('FPrint', '2.0')
from gi.repository import FPrint

os.environ.update(FP_DRIVERS_ALLOWLIST='gdix51c0', GDIX51C0_WARM_SESSION='1')
ctx = FPrint.Context.new()
devices = [dev for dev in ctx.get_devices() if dev.get_driver() == 'gdix51c0']
if len(devices) != 1:
    raise SystemExit('预期恰好一个 GDIX51C0 读头。')
sensor = devices[0]
state = Path(sys.argv[1])
if sys.argv[2] == '--replace-sensor-pairing':
    if os.path.lexists(state):
        raise SystemExit('已存在配对文件。')
    os.environ['GDIX51C0_PROVISION_PSK'] = 'random'
else:
    if not os.path.lexists(state):
        raise SystemExit('没有可验证的 Linux 配对文件。')
    meta = state.lstat()
    if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0 or
            stat.S_IMODE(meta.st_mode) != 0o600 or not meta.st_size):
        raise SystemExit('请检查配对文件的权限或持久化状态。')
sensor.open_sync()
sensor.close_sync()
PY
}

if [[ $1 == --replace-sensor-pairing ]]; then open_sensor "$1"; fi
# 用全新进程验证磁盘上的配对，不继承首次配对进程的密钥或写入开关。
open_sensor --check
printf 'Linux 配对有效，已在独立进程中重新建立传感器会话。\n'
