#!/usr/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# 只处理当前账户的 fprintd 状态文本。由用户明确指定实际手指。
set -euo pipefail
export PATH=/usr/bin
[[ $EUID != 0 ]] || { echo '请用当前桌面账户运行，不要使用 sudo。' >&2; exit 1; }
usage() { echo '请指定一根手指，例如 ./enroll.sh right-thumb（右手拇指）。' >&2; exit 2; }
[[ $# == 1 ]] || usage
finger=$1
case "$finger" in
    right-*) label=右手 ;;
    left-*) label=左手 ;;
    *) usage ;;
esac
case "${finger#*-}" in
    thumb) label+=拇指 ;;
    index-finger) label+=食指 ;;
    middle-finger) label+=中指 ;;
    ring-finger) label+=无名指 ;;
    little-finger) label+=小指 ;;
    *) usage ;;
esac
manager=net.reactivated.Fprint
device=/net/reactivated/Fprint/Device/0
listing=$(LC_ALL=C fprintd-list "$(id -un)")
[[ $listing == *'found 1 devices'* && $listing == *GDIX51C0* ]] || {
    echo '请先用 fprintd-list 确认当前只有一个 GDIX51C0 读头。' >&2
    exit 1
}
stages=$(busctl --system --timeout=5s get-property "$manager" "$device" "$manager.Device" num-enroll-stages)
[[ $stages =~ ^i\ [1-9][0-9]*$ ]] || exit 1
total=${stages#i }
notice=0
feedback() {
    local replacement
    printf '%s  %s\n' "$1" "$2"
    if command -v notify-send >/dev/null && [[ $notice =~ ^[0-9]+$ ]]; then
        replacement=$(timeout 2s notify-send -a '指纹读头' -e -t 12000 -p -r "$notice" "$1" "$2" 2>/dev/null) || replacement=''
        notice=$replacement
    fi
}

# 只在完全没有指纹时启动录入，保留所有已有模板。
if [[ $listing == *'has no fingers enrolled'* ]]; then
    pkcheck --action-id net.reactivated.fprint.device.enroll --process "$$" --allow-user-interaction >/dev/null
    passed=0
    complete=0
    shopt -s lastpipe
    if ! LC_ALL=C timeout -k 5s 180s stdbuf -oL -eL fprintd-enroll -f "$finger" |
        while IFS= read -r line; do
            printf '%s\n' "$line"
            case "$line" in
                *'Enrolling '*) feedback "录入${label}  0 / $total" '轻触指纹区约一秒，抬起后再放回。别按下电源键。' ;;
                *enroll-stage-passed*)
                    ((++passed))
                    feedback "$label  $passed / $total" '完全抬起，稍换位置后再次轻触。' ;;
                *enroll-completed*) complete=1 ;;
                *enroll-finger-not-centered*) feedback "请将${label}居中" '先抬起手指，再用指腹中央覆盖读头。' ;;
                *enroll-remove-and-retry*) feedback '请抬起手指' '手指离开读头，再次轻触。' ;;
                *enroll-*-retry*|*enroll-retry-*) feedback '请重试' '抬起后用指腹覆盖读头中央。' ;;
            esac
        done || (( ! complete )); then
        feedback '本次录入未完成' '请查看终端提示。'
        exit 1
    fi
elif [[ $listing != *"$finger"* ]]; then
    echo '此账户已有其他指纹，请用 fprintd 选择手指。' >&2
    exit 1
fi

listing=$(LC_ALL=C fprintd-list "$(id -un)")
[[ $listing == *"$finger"* ]] || { echo "未找到${label}模板。" >&2; exit 1; }
feedback "验证${label}" "${label}已录入。抬起后，用同一根手指再轻触一次。"
if result=$(LC_ALL=C timeout -k 5s 60s fprintd-verify -f "$finger") && [[ $result == *verify-match* ]]; then
    feedback '指纹匹配成功' "fprintd 已匹配保存的${label}。"
    printf '%s\n' "$result"
else
    feedback '未确认匹配' '指纹已保存，可再次运行本脚本验证。'
    printf '%s\n' "$result" >&2
    exit 1
fi
