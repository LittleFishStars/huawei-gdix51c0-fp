#!/usr/bin/bash
# SPDX-License-Identifier: LGPL-2.1-or-later
# ExecStartPre for the remaining slot of an already provisioned v1 trial.
# No device opens. Failures leave the optional runtime environment absent.
set -euo pipefail
umask 077
export PATH=/usr/bin LC_ALL=C
base=/opt/mrgf-fp-status
version=$base/before-reset
run=/run/mrgf-fp-status
slots=$base/runs

[[ ! -e $base/disabled && ! -L $base/disabled ]] || exit 0
[[ -f $slots/first/boot && ! -e $slots/second && ! -L $slots/second ]] || exit 0
[[ -d $run && ! -L $run && ! -e $run/trial.env && ! -L $run/trial.env ]] || exit 0
read -r boot < /proc/sys/kernel/random/boot_id
read -r first < "$slots/first/boot"
read -r initial < "$base/initial"
uuid='^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
[[ $boot =~ $uuid && $first =~ $uuid && $initial =~ $uuid ]] || exit 0
[[ $boot != "$first" && $boot != "$initial" && $first != "$initial" ]] || exit 0
read -r deadline < "$base/deadline"
[[ $deadline =~ ^[0-9]{10}$ && $EPOCHSECONDS -lt $deadline ]] || exit 0
read -r model < /sys/class/dmi/id/product_name
[[ $model == MRGF-XX ]] || exit 0

early_unused_bus() {
    local now messages
    read -r now _ < /proc/uptime || return 1
    [[ $now =~ ^[0-9]+\.[0-9]+$ && ${now%%.*} -lt 90 ]] || return 1
    read -r messages < "$base/spi-messages" || return 1
    [[ $messages == 0 ]]
}
early_unused_bus || exit 0

# Require a single poweroff request in the preceding system boot. Missing or
# ambiguous journals, reboots and failed checks leave the last slot unused.
previous=$(/usr/bin/journalctl --system --no-pager --quiet --boot=-1 --reverse \
    --lines=2 --output=cat --output-fields=UNIT _PID=1 JOB_RESULT=done \
    UNIT=poweroff.target UNIT=reboot.target) || exit 0
[[ $previous == poweroff.target ]] || exit 0
sha256sum --strict --status --check "$version/checksums" || exit 0
sha256sum --strict --status --check "$base/checksums" || exit 0
early_unused_bus || exit 0
[[ ! -e $base/disabled && ! -L $base/disabled && $EPOCHSECONDS -lt $deadline ]] || exit 0

# Reserve before publishing. Even if fprintd exits, the next invocation gets
# the normal driver. systemd owns and removes the per-invocation directory.
mkdir -m700 -- "$slots/second" || exit 0
printf '%s\n' "$boot" > "$slots/second/boot"
ln -sT -- "$version/library.env" "$run/trial.env"
