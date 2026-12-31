#!/usr/bin/bash
# SPDX-License-Identifier: LGPL-2.1-or-later
# ExecStartPre for one version observation. systemd clears trial.env before
# calling us. Only the manager arms the slot, under the same directory lock.
set -euo pipefail
umask 077
export PATH=/usr/bin LC_ALL=C
base=/opt/mrgf-fp-version-trial
state=/var/lib/mrgf-fp-version-trial
run=/run/mrgf-fp-version-trial
old_env=/run/mrgf-fp-status/trial.env

[[ -d $state && ! -L $state ]] || exit 0
cd -P -- "$state" || exit 0
exec 9<. || exit 0
flock --exclusive --nonblock 9 || exit 0
[[ . -ef $state && ! -L $state && $(stat -c %a -- .) == 700 ]] || exit 0
[[ -d slot && ! -L slot && ! -e slot/used && ! -L slot/used ]] || exit 0

available() {
    [[ ! -e disabled && ! -L disabled && -d $run && ! -L $run &&
       ! -e $run/trial.env && ! -L $run/trial.env && ! -e $old_env && ! -L $old_env ]]
}
available || exit 0
[[ -d $base && ! -L $base && -f $base/checksums && ! -L $base/checksums &&
   -f $base/library.env && ! -L $base/library.env ]] || exit 0
[[ ${INVOCATION_ID:-} =~ ^[[:xdigit:]]{32}$ ]] || exit 0
uuid='^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
# UUID + LF + ten decimal digits + LF. An extra line or a NUL is malformed.
[[ -f armed && ! -L armed && $(stat -c %s -- armed) == 48 ]] || exit 0
{ IFS= read -r initial && IFS= read -r deadline; } < armed || exit 0
IFS= read -r boot < /proc/sys/kernel/random/boot_id || exit 0
[[ $initial =~ $uuid && $boot =~ $uuid && $boot != "$initial" && $deadline =~ ^[0-9]{10}$ ]] || exit 0
IFS= read -r model < /sys/class/dmi/id/product_name || exit 0
[[ $model == MRGF-XX ]] || exit 0

eligible() {
    local now=$EPOCHSECONDS uptime messages
    available || return 1
    (( 10#$deadline > now && 10#$deadline - now <= 7 * 86400 )) || return 1
    read -r uptime _ < /proc/uptime || return 1
    [[ $uptime =~ ^([0-9]|[1-8][0-9])\.[0-9]+$ ]] || return 1
    IFS= read -r messages < /sys/bus/spi/devices/spi-GDIX51C0:00/statistics/messages || return 1
    [[ $messages == 0 ]]
}
eligible || exit 0

# Read only the active local system journal and its most recent rotation.
IFS= read -r machine < /etc/machine-id || exit 0
[[ $machine =~ ^[0-9a-f]{32}$ ]] || exit 0
journal=/var/log/journal/$machine
[[ -d $journal && ! -L $journal && -f $journal/system.journal && ! -L $journal/system.journal ]] || exit 0
files=(--file="$journal/system.journal")
last=
shopt -s nullglob
for part in "$journal"/system@*.journal; do
    [[ -f $part && ! -L $part ]] || exit 0
    if [[ -z $last || $part -nt $last ]]; then
        last=$part
    fi
done
if [[ -n $last ]]; then
    files+=(--file="$last")
fi
previous=$(/usr/bin/journalctl "${files[@]}" --no-pager --quiet --boot="${boot//-/}-1" --reverse \
    --lines=2 --output=cat --output-fields=UNIT _PID=1 JOB_RESULT=done \
    UNIT=poweroff.target UNIT=reboot.target) || exit 0
[[ $previous == poweroff.target ]] || exit 0
(cd "$base" && sha256sum --strict --status -c checksums) || exit 0
eligible || exit 0

# The reservation survives restart, including failure between mkdir and ln.
mkdir -m700 -- slot/used || exit 0
printf '%s\n' "$boot" > slot/used/boot || exit 0
printf '%s\n' "${INVOCATION_ID,,}" > slot/used/invocation || exit 0
# Persist these specific entries before exposing the environment for this boot.
sync -- slot/used/boot slot/used/invocation slot/used slot || exit 0
eligible || exit 0
ln -sT -- "$base/library.env" "$run/trial.env" || exit 0
