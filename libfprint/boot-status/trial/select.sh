#!/usr/bin/bash
# SPDX-License-Identifier: LGPL-2.1-or-later
# ExecStartPre for one version observation. systemd clears trial.env before
# calling us. Only the manager arms the slot, under the same directory lock.
set -euo pipefail
umask 077
export PATH=/usr/bin LC_ALL=C
case $#:${1-} in
    0:) name=mrgf-fp-version-trial ;;
    1:--version-phases) name=mrgf-fp-version-phases ;;
    *) exit 0 ;;
esac
base=/opt/$name
state=/var/lib/$name
run=/run/$name
old_env=/run/mrgf-fp-status/trial.env

[[ -d $state && ! -L $state ]] || exit 0
cd -P -- "$state" || exit 0
exec 9<. || exit 0
flock --exclusive --nonblock 9 || exit 0
[[ . -ef $state && ! -L $state && $(stat -c %a -- .) == 700 ]] || exit 0
[[ -d slot && ! -L slot && ! -e slot/used && ! -L slot/used ]] || exit 0

absent() { [[ ! -e $1 && ! -L $1 ]]; }
private_dir() { [[ -d $1 && ! -L $1 && -O $1 && $(stat -c %a -- "$1") == 700 ]]; }
read_record() {
    [[ -f $1 && ! -L $1 && -O $1 && $(stat -c %a:%s -- "$1") == "600:$2" ]] &&
        IFS= read -r REPLY < "$1" && [[ $REPLY =~ $3 ]]
}

v3_state=/var/lib/mrgf-fp-version-trial
v3_run=/run/mrgf-fp-version-trial
v3_lock=

v3_clear() {
    local used=$v3_state/slot/used disabled=$v3_state/disabled REPLY
    absent "$v3_run/trial.env" && [[ ! -L $v3_run ]] || return 1
    if [[ -n $v3_lock ]]; then
        [[ ! -L $v3_state && $v3_state -ef /dev/fd/$v3_lock ]]
        return
    fi
    if absent "$v3_state"; then
        absent "$v3_run" && absent /opt/mrgf-fp-version-trial &&
            absent /etc/systemd/system/fprintd.service.d/75-mrgf-fp-version.conf
        return
    fi
    # 74 precedes the deployed 75. Yield to a pending v3 before taking its
    # read-only directory lock; validate its terminal receipts once under lock.
    private_dir "$v3_state" && [[ -d $used || -f $disabled ]] || return 1
    exec {v3_lock}<"$v3_state" || return 1
    flock --shared --nonblock "$v3_lock" && [[ $v3_state -ef /dev/fd/$v3_lock ]] || return 1
    absent "$disabled" || read_record "$disabled" 9 '^disabled$' || return 1
    absent "$v3_state/slot" || private_dir "$v3_state/slot" || return 1
    if absent "$used"; then
        [[ -f $disabled ]]
        return
    fi
    private_dir "$used" && read_record "$used/boot" 37 "$uuid" && [[ $REPLY != "$boot" ]] &&
        read_record "$used/invocation" 33 '^[0-9a-f]{32}$'
}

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
    [[ $messages == 0 ]] || return 1
    [[ $name != mrgf-fp-version-phases ]] || v3_clear
}
eligible || exit 0

# A single boot can span several local system journals. Include every retained
# rotation for the phases trial so journalctl can locate the preceding boot.
IFS= read -r machine < /etc/machine-id || exit 0
[[ $machine =~ ^[0-9a-f]{32}$ ]] || exit 0
journal=/var/log/journal/$machine
[[ -d $journal && ! -L $journal && -f $journal/system.journal && ! -L $journal/system.journal ]] || exit 0
files=(--file="$journal/system.journal")
last=
shopt -s nullglob
for part in "$journal"/system@*.journal; do
    [[ -f $part && ! -L $part ]] || exit 0
    if [[ $name == mrgf-fp-version-phases ]]; then
        files+=(--file="$part")
    elif [[ -z $last || $part -nt $last ]]; then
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
