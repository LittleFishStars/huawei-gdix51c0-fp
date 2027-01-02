#!/usr/bin/bash
# SPDX-License-Identifier: LGPL-2.1-or-later
# Build in a fresh directory. No installation or device access.
set -euo pipefail
umask 077
ulimit -c 0
export LC_ALL=C.UTF-8 GIT_TERMINAL_PROMPT=0
here=$(dirname "$(realpath -e -- "$0")")
diagnostic_flags=''
case ${1-} in
    --version-phases) diagnostic_flags=' -DMRGF_VERSION_PHASES'; shift ;;
    --pov-counters) diagnostic_flags=' -DMRGF_VERSION_PHASES -DMRGF_POV_COUNTERS'; shift ;;
    --ack-flags) diagnostic_flags=' -DMRGF_VERSION_PHASES -DMRGF_POV_COUNTERS -DMRGF_ACK_FLAGS'; shift ;;
esac
if (( $# != 1 )) || [[ $1 == -* ]]; then
    printf 'Usage: %s [--version-phases|--pov-counters|--ack-flags] <fresh-dir>\n' "$0" >&2
    exit 2
fi
[[ $EUID != 0 && ! -e $1 && ! -L $1 ]]
mkdir -m700 -- "$1"
cd -- "$1"
lib=80a4b5ec612892c5c056c48dddaa561452cf37ec
spi=ddd4843bc4978c5d77f6d1ae49cce4ddad718de4
if [[ -n ${FP_ARCHIVES:-} ]]; then
    cp -- "${FP_ARCHIVES:?}/exact.tar.gz" "${FP_ARCHIVES:?}/source.tar.gz" .
else
    git init -q upstream
    git -C upstream fetch -q --no-tags --depth=1 https://gitlab.freedesktop.org/libfprint/libfprint.git "$lib"
    [[ $(git -C upstream rev-parse FETCH_HEAD) == "$lib" ]]
    git -C upstream archive --format=tar --prefix="libfprint-$lib/" "$lib" | gzip -n -6 > exact.tar.gz
    curl -fLsS --proto '=https' --max-time 90 -o source.tar.gz \
        "https://codeload.github.com/snikulin/libfprint-goodix-spi/tar.gz/$spi"
fi
sha256sum --strict -c - <<'SUMS'
32edbc02a1eb008cb7a0e3e581fe95dada564dd8bc52d547750c5b4939d29411  exact.tar.gz
d01c34c2c5ea4ec6e32b8b3302abf54e4b3757ad5d87560db6a58b1dd29a806c  source.tar.gz
SUMS
mkdir src goodix
tar -xzf exact.tar.gz --strip-components=1 -C src
tar -xzf source.tar.gz --strip-components=1 -C goodix "libfprint-goodix-spi-$spi/"{lib,drivers,integration,tests,LICENSE}
mkdir -p src/libfprint/{lib,drivers/goodix-spi} src/tests/goodix-spi
cp -r goodix/drivers/* src/libfprint/drivers/
cp -r goodix/lib/goodix src/libfprint/lib/
cp -r goodix/tests/goodix-* src/tests/goodix-spi/
cp goodix/integration/libfprint-drivers/meson.build src/libfprint/drivers/goodix-spi/
cp goodix/integration/libfprint-tests/meson.build src/tests/goodix-spi/
for p in libfprint-1.94.100.patch chip-check.patch; do
    patch --batch -d src -Np1 -F0 < "$here/../$p"
done
git -C src apply "$here/observe.patch"
listeners=(src/libfprint/drivers/*/*-listener.c)
[[ ${#listeners[@]} == 1 && -f ${listeners[0]} ]]
driver=${listeners[0]%/*}
cp "$here/boot-status.h" "$here/before-reset.h" "$driver/"
compile_test() {
    cc -std=gnu11 -Wall -Wextra -Werror -Wswitch-enum -O1 -g -fno-omit-frame-pointer \
        -fsanitize=address,undefined -fno-sanitize-recover=all -I"$driver" \
        "$@" src/libfprint/lib/goodix/common/goodix-wire.c \
        $(pkg-config --cflags gio-2.0 libgpiod) $(pkg-config --libs gio-2.0)
}
compile_test -o test-status "$here/test-boot-status.c"
./test-status
./test-status retry
compile_test -DMRGF_POV_COUNTERS -o test-counters "$here/test-boot-status.c"
./test-counters
./test-counters retry
compile_test -o test-before-reset "$here/test-before-reset.c" \
    -Wl,--wrap={write,ioctl,clock_gettime,g_get_real_time,g_usleep,g_file_get_contents,gpiod_line_request_get_value}
for mode in pre-only v1 other late silent invalid valid; do
    ./test-before-reset "$mode"
done
python3 -I -S -B "$here/test-version-probe.py" "$driver" "$PWD"
python3 -I -S -B "$here/test-pov-frame.py" "$driver" "$PWD"
python3 -I -S -B "$here/test-report.py"
python3 -I -S -B "$here/trial/test-select.py"
python3 -I -S -B "$here/trial/test-manage.py"
export CFLAGS="-march=x86-64 -mtune=generic -O2 -pipe -fno-plt -fexceptions -Wp,-D_FORTIFY_SOURCE=3 -Wformat -Werror=format-security -fstack-protector-strong -fstack-clash-protection -fcf-protection -fno-omit-frame-pointer -mno-omit-leaf-frame-pointer -ffile-prefix-map=$PWD=/usr/src/fp-status -flto=auto"
CFLAGS+="$diagnostic_flags"
export CXXFLAGS="$CFLAGS -Wp,-D_GLIBCXX_ASSERTIONS"
export LDFLAGS='-Wl,-O1 -Wl,--sort-common -Wl,--as-needed -Wl,-z,relro -Wl,-z,now -Wl,-z,pack-relative-relocs -flto=auto'
meson setup build src --buildtype=release --prefix=/usr -Ddoc=false -Dintrospection=false \
    -Dgtk-examples=false -Dinstalled-tests=false -Dudev_hwdb=disabled
ninja -C build -j4
meson test -C build --no-rebuild --suite unit-tests --suite data --print-errorlogs
strip -o libfprint-2.so.2 build/libfprint/libfprint-2.so.2.0.0
sha256sum libfprint-2.so.2
