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
    1:--retry-empty) name=mrgf-fp-retry-empty ;;
    1:--pov-counters) name=mrgf-fp-pov-counters ;;
    1:--ack-flags) name=mrgf-fp-ack-flags ;;
    1:--ack-early) name=mrgf-fp-ack-early ;;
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

phase_state=/var/lib/mrgf-fp-version-phases
phase_run=/run/mrgf-fp-version-phases
phase_base=/opt/mrgf-fp-version-phases
phase_lock=
retry_state=/var/lib/mrgf-fp-retry-empty
retry_run=/run/mrgf-fp-retry-empty
retry_lock=
counters_state=/var/lib/mrgf-fp-pov-counters
counters_run=/run/mrgf-fp-pov-counters
counters_lock=
ack_state=/var/lib/mrgf-fp-ack-flags
ack_run=/run/mrgf-fp-ack-flags
ack_base=/opt/mrgf-fp-ack-flags
ack_lock=

# Check a prior reservation against the copy pinned by the next installer.
# Keep read-only locks through the final recheck and publication.
source_unchanged() {
    local parent=$1 runtime=$2 saved=$3 used=$1/slot/used REPLY fd prior_boot prior_invocation
    local -n lock=$4
    private_dir "$parent" && absent "$parent/disabled" &&
        [[ ! -L $runtime ]] && absent "$runtime/trial.env" || return 1
    if [[ -z $lock ]]; then
        exec {fd}<"$parent" || return 1
        flock --shared --nonblock "$fd" || return 1
        lock=$fd
    fi
    [[ $parent -ef /dev/fd/$lock ]] &&
        private_dir "$parent/slot" && private_dir "$used" &&
        read_record "$used/boot" 37 "$uuid" && [[ $REPLY != "$boot" ]] || return 1
    prior_boot=$REPLY
    read_record "$saved/source-boot" 37 "$uuid" && [[ $REPLY == "$prior_boot" ]] &&
        read_record "$used/invocation" 33 '^[0-9a-f]{32}$' || return 1
    prior_invocation=$REPLY
    read_record "$saved/source-invocation" 33 '^[0-9a-f]{32}$' &&
        [[ $REPLY == "$prior_invocation" ]] || return 1
    if [[ $name == mrgf-fp-ack-* ]]; then
        # eligible() starts a fresh set on every pass through the chain.
        [[ ! -v 'seen_ids[$prior_boot]' && ! -v 'seen_ids[$prior_invocation]' ]] || return 1
        seen_ids[$prior_boot]=1
        seen_ids[$prior_invocation]=1
    fi
}

borrowed_library_ok() {
    local directory digest
    case $name in
        mrgf-fp-retry-empty)
            directory=$phase_base
            digest=fd2dc74eb3bcdcb3ca70bea52a134359dbe85d84a614e77dbafcc911e9131619 ;;
        mrgf-fp-ack-early)
            directory=$ack_base
            digest=f425ce0c9352f23f3035cda02f9fea65bf567dd3e1f9d37008f469d08fd9fae7 ;;
        *) return 0 ;;
    esac
    local lib=$directory/libfprint-2.so.2
    [[ -d $directory && ! -L $directory && -O $directory &&
       -f $lib && ! -L $lib && -O $lib && $(stat -c %a -- "$directory" "$lib") == $'755\n755' ]] &&
        printf '%s  %s\n' "$digest" "$lib" | sha256sum --strict --status --check
}

available() {
    [[ ! -e disabled && ! -L disabled && -d $run && ! -L $run &&
       ! -e $run/trial.env && ! -L $run/trial.env && ! -e $old_env && ! -L $old_env &&
       ( $name != mrgf-fp-ack-* || ! -L ${old_env%/*} ) ]]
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
case $name in
    mrgf-fp-retry-empty|mrgf-fp-pov-counters|mrgf-fp-ack-*)
        private_dir slot && private_dir "$run" && [[ -O armed && $(stat -c %a -- armed) == 600 ]] || exit 0 ;;
esac

eligible() {
    local now=$EPOCHSECONDS uptime messages child=.
    local -A seen_ids=(["$boot"]=1 ["${INVOCATION_ID,,}"]=1)
    available || return 1
    case $name in
        mrgf-fp-ack-early)
            source_unchanged "$ack_state" "$ack_run" "$child" ack_lock || return 1
            child=$ack_state ;&
        mrgf-fp-ack-flags)
            source_unchanged "$counters_state" "$counters_run" "$child" counters_lock || return 1
            child=$counters_state ;&
        mrgf-fp-pov-counters)
            source_unchanged "$retry_state" "$retry_run" "$child" retry_lock || return 1
            child=$retry_state ;&
        mrgf-fp-retry-empty)
            source_unchanged "$phase_state" "$phase_run" "$child" phase_lock || return 1 ;;
    esac
    (( 10#$deadline > now && 10#$deadline - now <= 7 * 86400 )) || return 1
    read -r uptime _ < /proc/uptime || return 1
    [[ $uptime =~ ^([0-9]|[1-8][0-9])\.[0-9]+$ ]] || return 1
    IFS= read -r messages < /sys/bus/spi/devices/spi-GDIX51C0:00/statistics/messages || return 1
    [[ $messages == 0 ]] || return 1
    [[ $name == mrgf-fp-version-trial ]] || v3_clear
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
    if [[ $name != mrgf-fp-version-trial ]]; then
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
borrowed_library_ok || exit 0
eligible || exit 0

# The reservation survives restart, including failure between mkdir and ln.
mkdir -m700 -- slot/used || exit 0
printf '%s\n' "$boot" > slot/used/boot || exit 0
printf '%s\n' "${INVOCATION_ID,,}" > slot/used/invocation || exit 0
# Persist these specific entries before exposing the environment for this boot.
sync -- slot/used/boot slot/used/invocation slot/used slot || exit 0
borrowed_library_ok || exit 0
eligible || exit 0
ln -sT -- "$base/library.env" "$run/trial.env" || exit 0
case $name in
    mrgf-fp-retry-empty|mrgf-fp-pov-counters|mrgf-fp-ack-*) echo "$name environment published" ;;
esac
