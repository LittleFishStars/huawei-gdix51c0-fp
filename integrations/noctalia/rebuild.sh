#!/usr/bin/bash
# Run from a fresh copy of this directory as an ordinary user. No installation.
# Requires the Noctalia Greeter build dependencies, including stb and Meson.
set -euo pipefail
if [[ $EUID -lt 1000 || -e src || -e build || ! -f startup.patch || ! -f prepare-test.py ]]; then
    echo 'Use an ordinary account in a fresh copy of the integration directory.' >&2
    exit 1
fi
unset WAYLAND_DISPLAY WAYLAND_SOCKET DBUS_SESSION_BUS_ADDRESS GREETD_SOCK DISPLAY NIRI_SOCKET TEST_BINARY
export XDG_CACHE_HOME="$PWD/cache"
git clone --quiet --depth 1 --branch v1.7.3 --single-branch https://github.com/noctalia-dev/noctalia-greeter.git src
[[ $(git -C src rev-parse HEAD) == 559bb9691e0ead9fecc19a7e6bc3dcb176ee10bf ]]
git -C src archive --format=tar HEAD | sha256sum -c <(printf '%s  -\n' 'b0fdb427b1fadf3d4deddde5e3874916ecfe651ff559e4770c760b453165a3d7')
git -C src apply --check ../startup.patch
git -C src apply ../startup.patch
meson setup build src --prefix=/usr --datadir=/usr/share --buildtype=release --wrap-mode=nodownload \
    -Db_lto=false -Dcpp_args="-ffile-prefix-map=$PWD=/usr/src/noctalia-greeter -fstack-protector-strong -fstack-clash-protection -D_FORTIFY_SOURCE=3" \
    -Dcpp_link_args='-Wl,-z,relro,-z,now'
mapfile -t targets < <(meson introspect --targets build | python3 -I -B -c '
import json, sys
for t in json.load(sys.stdin):
    if t["type"] == "executable":
        print(t["name"])')
[[ ${#targets[@]} -gt 0 ]]
ninja -C build -j4 "${targets[@]}"
python3 -I -B prepare-test.py
NOCTALIA_GREETER_ASSETS_DIR="$PWD/src/assets" meson test -C build --no-rebuild --print-errorlogs -j2
python3 -I -B check-flow.py
sha256sum build/release-greeter
