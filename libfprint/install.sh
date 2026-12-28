#!/usr/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Probe the actual chip before making a persistent change. Never pair here.
set -euo pipefail
export PATH=/usr/bin LC_ALL=C
umask 077

name=huawei-mrgf-fprint
prefix=/opt/huawei-mrgf-fprint
unit=/etc/systemd/system/fprintd.service.d/50-huawei-mrgf.conf
rule=/etc/udev/rules.d/71-huawei-mrgf-fprint.rules
local_files=(check-chip libfprint-2.so.2 "${unit##*/}" "${rule##*/}" COPYING LICENSE)
node=spi-GDIX51C0:00
dev=/sys/bus/spi/devices/$node
driver=/sys/bus/spi/drivers/spidev
mode=${1:-probe}
here=$(dirname "$(realpath "$0")")
stage=''
trial_conf=''
made_trial_dir=0
bound=0
installed=0
local_install=0

die() { printf '%s\n' "$*" >&2; exit 1; }
case "$mode" in
    probe|trial|install|install-local|remove) ;;
    *) die '用法：sudo ./install.sh [probe|trial|install|install-local|remove]' ;;
esac
[[ $EUID == 0 ]] || die '请在本机用 sudo 运行此脚本。'

release_sensor() {
    if [[ $(readlink -f "$dev/driver") == "$driver" ]]; then
        printf '%s\n' "$node" > "$driver/unbind" || return 1
    fi
    if [[ ! -L $dev/driver && $(<"$dev/driver_override") == spidev ]]; then
        printf '\n' > "$dev/driver_override" || return 1
    fi
}

# Remove only our own links and named files. Never recurse into /opt.
remove_local() {
    local link
    [[ $(realpath "$prefix") == /opt/huawei-mrgf-fprint ]] || return 1
    for link in "$unit" "$rule"; do
        if [[ -L $link && $(readlink "$link") == "$prefix/${link##*/}" ]]; then
            [[ $(realpath "${link%/*}") == "${link%/*}" ]] || return 1
            unlink "$link" || return 1
        fi
    done
    if [[ -f $prefix/.created-unit-dir && $(realpath -m "${unit%/*}") == "${unit%/*}" && -d ${unit%/*} ]]; then
        rmdir --ignore-fail-on-non-empty "${unit%/*}" || return 1
    fi
    (cd "$prefix" && rm -f -- "${local_files[@]}" .managed .created-unit-dir .checksums) || return 1
    rmdir --ignore-fail-on-non-empty "$prefix"
}

install_local() {
    local link
    for link in "$prefix" "$unit" "$rule"; do
        [[ ! -e $link && ! -L $link ]] || die "保留已有路径 $link"
        [[ $(realpath -m "$link") == "$link" ]] || die "安装路径被重定向 $link"
    done
    mkdir -m755 "$prefix"
    local_install=1
    install -m755 "$stage/check-chip" "$stage/libfprint-2.so.2" "$prefix/"
    bsdtar -xf "$package" -C "$prefix" --strip-components 4 \
        "usr/share/licenses/$name/COPYING" "usr/share/licenses/$name/LICENSE"
    bsdtar -xOf "$package" usr/lib/systemd/system/fprintd.service.d/50-huawei-mrgf.conf \
        | sed "s|/usr/lib/$name|$prefix|g" > "$prefix/${unit##*/}"
    bsdtar -xOf "$package" usr/lib/udev/rules.d/71-huawei-mrgf-fprint.rules > "$prefix/${rule##*/}"
    chmod 644 "$prefix/${unit##*/}" "$prefix/${rule##*/}" "$prefix/COPYING" "$prefix/LICENSE"
    (cd "$prefix" && sha256sum -- "${local_files[@]}" > .checksums)
    if [[ ! -d ${unit%/*} ]]; then
        mkdir -m755 "${unit%/*}"
        touch "$prefix/.created-unit-dir"
    fi
    ln -sT "$prefix/${unit##*/}" "$unit"
    ln -sT "$prefix/${rule##*/}" "$rule"
    printf '%s\n' "$name" > "$prefix/.managed"
    udevadm control --reload-rules
}

# ShellCheck does not follow EXIT traps through the trap reset below.
# shellcheck disable=SC2329
cleanup() {
    local rc=$?
    trap - EXIT
    set +e
    if [[ $trial_conf == /run/systemd/system/fprintd.service.d/90-mrgf-????????.conf &&
          $(realpath "$trial_conf") == "$trial_conf" ]]; then
        systemctl stop fprintd.service || rc=1
        rm -f -- "$trial_conf" || rc=1
        systemctl daemon-reload || rc=1
    fi
    if (( made_trial_dir )) && [[ $(realpath /run/systemd/system/fprintd.service.d) == /run/systemd/system/fprintd.service.d ]]; then
        rmdir --ignore-fail-on-non-empty /run/systemd/system/fprintd.service.d || rc=1
    fi
    if (( installed || local_install )); then
        printf '恢复发行版 fprintd。\n' >&2
        systemctl stop fprintd.service
        if (( local_install )); then
            remove_local || printf '请检查独立安装目录。\n' >&2
        else
            pacman -R --noconfirm "$name" || printf '请检查 pacman 卸载结果。\n' >&2
        fi
        systemctl daemon-reload
        udevadm control --reload-rules
    fi
    if (( bound )); then
        release_sensor || { printf '请重启以释放临时绑定。\n' >&2; rc=1; }
    fi
    if [[ $stage == /run/huawei-mrgf-fprint.???????? && $(realpath "$stage") == "$stage" ]]; then
        rm -f -- "$stage/check-chip" "$stage/libfprint-2.so.2" "$stage/package.pkg.tar.zst" "$stage/50-huawei-mrgf.conf"
        rmdir -- "$stage"
    fi
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP

if [[ ( $mode == install || ( $mode == remove && ! -f $prefix/.managed ) ) && -e /var/lib/pacman/db.lck ]]; then
    die 'pacman 数据库正忙。等其他安装事务结束后再试。'
fi

if [[ $mode == remove ]]; then
    if [[ -f $prefix/.managed && $(<"$prefix/.managed") == "$name" ]]; then
        [[ $(realpath "$prefix") == "$prefix" ]] || die '独立目录被重定向。'
        (cd "$prefix" && sha256sum --quiet --strict -c .checksums) || die '独立安装文件有变动，保留现场。'
        systemctl stop fprintd.service
        remove_local
    else
        pacman -Q "$name" >/dev/null || die '本机未安装此包。'
        systemctl stop fprintd.service
        pacman -R --noconfirm "$name"
    fi
    systemctl daemon-reload
    udevadm control --reload-rules
    if [[ -d $dev && $(<"$dev/driver_override") == spidev ]]; then
        release_sensor
    fi
    printf '驱动已卸载，保留已有指纹和配对数据。\n'
    exit 0
fi

[[ $(</sys/class/dmi/id/product_name) == MRGF-XX ]] || die '机型与 MRGF-XX 不匹配。'
[[ -d $dev && $(<"$dev/modalias") == acpi:GDIX51C0:* ]] || die '未发现对应的 SPI 设备。'
[[ -c /dev/gpiochip0 && $(realpath /sys/bus/gpio/devices/gpiochip0) == */INTC1055:00/gpiochip0 ]] ||
    die 'GPIO 控制器与本机引脚映射不匹配。'
if [[ $mode != probe ]] && { [[ -e $prefix ]] || pacman -Qq "$name" &>/dev/null; }; then
    die '此包已安装，可运行 probe 复测。'
fi
if [[ -L $dev/driver ]]; then
    [[ $mode == probe && $(realpath "$dev/driver") == "$driver" ]] ||
        die "已有驱动绑定 $(readlink "$dev/driver")，保持原状。"
else
    override=$(<"$dev/driver_override")
    [[ -z $override || $override == '(null)' ]] || die "已有 driver_override=$override，保持原状。"
fi

package="$here/../dist/huawei-mrgf-fprint-1.94.100.r20261213-1-x86_64.pkg.tar.zst"
[[ -f $package ]] || die "找不到构建好的包 $package"
stage=$(mktemp -d /run/huawei-mrgf-fprint.XXXXXXXX)
install -m600 "$package" "$stage/package.pkg.tar.zst"
package=$stage/package.pkg.tar.zst
[[ $(pacman -Qqp "$package") == "$name" ]] || die '包名不符。'
bsdtar -xf "$package" -C "$stage" --strip-components 3 \
    "usr/lib/$name/check-chip" "usr/lib/$name/libfprint-2.so.2"

if [[ ! -L $dev/driver ]]; then
    modprobe spidev
    [[ ! -L $dev/driver ]] || die '设备刚被其他驱动绑定，退出。'
    printf 'spidev\n' > "$dev/driver_override"
    bound=1
    printf '%s\n' "$node" > "$driver/bind"
    udevadm settle --timeout=5
fi
[[ $(readlink -f "$dev/driver") == "$driver" ]] || die 'spidev 绑定失败。'
timeout -k 2s 30s env -i PATH=/usr/bin LC_ALL=C "$stage/check-chip"
if [[ $mode == probe ]]; then exit 0; fi

# A trial uses the packaged unit configuration in /run for one service start.
if [[ $mode == trial ]]; then
    bsdtar -xOf "$package" usr/lib/systemd/system/fprintd.service.d/50-huawei-mrgf.conf \
        | sed "s|/usr/lib/$name|$stage|g" > "$stage/50-huawei-mrgf.conf"
    if [[ ! -d /run/systemd/system/fprintd.service.d ]]; then
        mkdir -m755 /run/systemd/system/fprintd.service.d
        made_trial_dir=1
    fi
    [[ $(realpath /run/systemd/system/fprintd.service.d) == /run/systemd/system/fprintd.service.d ]] || die '临时配置目录不是预期路径。'
    trial_conf=$(mktemp /run/systemd/system/fprintd.service.d/90-mrgf-XXXXXXXX.conf)
    install -m644 "$stage/50-huawei-mrgf.conf" "$trial_conf"
elif [[ $mode == install-local ]]; then
    install_local
else
    (umask 022; pacman -U --noconfirm "$package")
    installed=1
    udevadm control --reload-rules
fi
systemctl daemon-reload
systemctl restart fprintd.service
manager=net.reactivated.Fprint
objects=$(busctl --system --timeout=8s call "$manager" /net/reactivated/Fprint/Manager \
    "$manager.Manager" GetDevices)
while IFS= read -r path; do
    [[ $path =~ ^/net/reactivated/Fprint/Device/[0-9]+$ ]] || continue
    label=$(busctl --system --timeout=5s get-property "$manager" "$path" "$manager.Device" name)
    if [[ $label == *GDIX51C0* ]]; then
        stages=$(busctl --system --timeout=5s get-property "$manager" "$path" "$manager.Device" num-enroll-stages)
        [[ $stages =~ ^i\ [1-9][0-9]*$ ]] || die '录入阶段数无效。'
        if [[ $mode == install || $mode == install-local ]]; then
            installed=0
            local_install=0
            bound=0
        fi
        printf 'fprintd 已识别 %s，录入需 %s 个阶段。未写入配对密钥，未录入指纹。\n' "$label" "${stages#i }"
        if [[ -s /var/lib/fprint/gdix51c0.psk ]]; then
            printf '已有 Linux 配对文件，尚未验证配对是否有效。\n'
        else
            printf '未发现 Linux 配对文件。首次配对可能影响 Windows Hello。\n'
        fi
        exit 0
    fi
done < <(printf '%s\n' "$objects" | tr '"' '\n')
die 'fprintd 未列出 GDIX51C0，回退本次安装。'
