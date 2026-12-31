# SPDX-License-Identifier: LGPL-2.1-or-later
"""打包、安装或撤销 MRGF-XX 的单次冷启动版本查询对照。"""

import argparse
import fcntl
import hashlib
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

NAME = "mrgf-fp-version-trial"
BASE = Path("/opt") / NAME
STATE = Path("/var/lib") / NAME
ENTRY = Path("/run") / NAME / "trial.env"
DROP = Path("/etc/systemd/system/fprintd.service.d/75-mrgf-fp-version.conf")
NORMAL = Path("/opt/huawei-mrgf-fprint")
MODEL = Path("/sys/class/dmi/id/product_name")
BOOT = Path("/proc/sys/kernel/random/boot_id")
UNIT = "fprintd.service"
LIB = "libfprint-2.so.2"
LIB_SHA256 = "dbfaf0cbcd3c57bf4124cdc3010bc2feeae42075fa306a324dad07f0e3a72809"
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
SUPPORT = ("library.env", "select.sh", DROP.name)
NAMES = (LIB, *SUPPORT, "report.py")


def manifest(files):
    return "".join(
        f"{hashlib.sha256(files[name]).hexdigest()}  {name}\n" for name in NAMES
    ).encode("ascii")


def check_library(data):
    if hashlib.sha256(data).hexdigest() != LIB_SHA256:
        raise ValueError("实验库 SHA-256 与已验证的 v3 构建不符")


def pack(library, output):
    here = Path(__file__).resolve().parent
    files = {name: (here / name).read_bytes() for name in SUPPORT}
    files[LIB] = library.read_bytes()
    check_library(files[LIB])
    files["report.py"] = (here.parent / "report.py").read_bytes()
    files["checksums"] = manifest(files)
    files["__main__.py"] = Path(__file__).read_bytes()
    with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
        archive = Path(scratch) / "trial.pyz"
        with zipfile.ZipFile(archive, "w") as bundle:
            for name, data in sorted(files.items()):
                info = zipfile.ZipInfo(name)  # 固定 ZIP 时间，便于复建核对。
                info.external_attr = 0o100644 << 16
                bundle.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
        os.link(archive, output)
    print(f"安装包已生成  {output}")


def payload(archive):
    with zipfile.ZipFile(archive) as bundle:
        if sorted(bundle.namelist()) != sorted((*NAMES, "checksums", "__main__.py")):
            raise ValueError("安装包文件清单不符")
        files = {name: bundle.read(name) for name in NAMES}
        check_library(files[LIB])
        files["checksums"] = manifest(files)
        if files["checksums"] != bundle.read("checksums"):
            raise ValueError("安装包内容与校验清单不符")
    return files


def trusted_directory(path, create_mode=None):
    if create_mode is not None:
        try:
            path.mkdir(mode=create_mode)
        except FileExistsError:
            pass
        else:
            path.chmod(create_mode)
            sync_directory(path.parent)
    metadata = path.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
        or metadata.st_mode & 0o022
        or (create_mode is not None and stat.S_IMODE(metadata.st_mode) != create_mode)
    ):
        raise ValueError(f"目录的类型、所有者或权限与预期不符  {path}")


def sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def state_lock(create=False):
    trusted_directory(STATE.parent)
    trusted_directory(STATE, 0o700 if create else None)
    fd = os.open(STATE, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def same_file(path, data, mode):
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
        or stat.S_IMODE(metadata.st_mode) != mode
        or path.read_bytes() != data
    ):
        raise ValueError(f"现有文件与本次安装不符  {path}")
    return True


def put_once(path, data, mode):
    """在受管目录锁内发布完整文件。中断重试时复用相同内容。"""
    pending = path.with_name(f".{path.name}.mrgf-installing")
    if same_file(path, data, mode):
        pending.unlink(missing_ok=True)
        return
    pending.unlink(missing_ok=True)
    try:
        fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        os.link(pending, path)
    finally:
        pending.unlink(missing_ok=True)
    sync_directory(path.parent)


def run(*args, library_path=None):
    env = {"PATH": "/usr/bin", "LC_ALL": "C", "SYSTEMD_COLORS": "0"}
    if library_path is not None:
        env["LD_LIBRARY_PATH"] = library_path
    return subprocess.run(
        args, env=env, text=True, check=True, stdout=subprocess.PIPE, timeout=30
    ).stdout


def check_resolution(directories):
    listing = run(
        "/usr/bin/ld.so",
        "--list",
        "/usr/lib/fprintd",
        library_path=":".join(map(str, directories)),
    )
    mappings = [line.split() for line in listing.splitlines()]
    if not any(row[:3] == [LIB, "=>", str(directories[0] / LIB)] for row in mappings):
        raise ValueError("动态加载器解析的指纹库路径与预期不符")


def loaded():
    fields = (
        "LoadState",
        "NeedDaemonReload",
        "DropInPaths",
        "RuntimeDirectory",
        "RuntimeDirectoryMode",
        "RuntimeDirectoryPreserve",
        "EnvironmentFiles",
        "ReadWritePaths",
        "ExecStartPre",
        "ExecStart",
    )
    result = run("/usr/bin/systemctl", "show", "--property=" + ",".join(fields), UNIT)
    properties = {}
    for line in result.splitlines():
        name, separator, value = line.partition("=")
        if separator:
            properties[name] = f"{properties.get(name, '')} {value}".strip()
    return properties


def check_loaded():
    props = loaded()
    pre = props.get("ExecStartPre", "")
    cleanup = f"/usr/bin/rm -f -- {ENTRY}"
    selector = str(BASE / "select.sh")
    paths = props.get("ReadWritePaths", "").split()
    if not (
        props.get("LoadState") == "loaded"
        and props.get("NeedDaemonReload") == "no"
        and str(DROP) in props.get("DropInPaths", "").split()
        and NAME in props.get("RuntimeDirectory", "").split()
        and props.get("RuntimeDirectoryMode") == "0700"
        and props.get("RuntimeDirectoryPreserve") == "no"
        and props.get("EnvironmentFiles", "").endswith(f"{ENTRY} (ignore_errors=yes)")
        and str(STATE / "slot") in (p.removeprefix("-") for p in paths)
        and cleanup in pre
        and selector in pre
        and pre.index(cleanup) < pre.index(selector)
        and "path=/usr/lib/fprintd ;" in props.get("ExecStart", "")
    ):
        raise ValueError(
            "systemd 加载的指纹服务配置与预期不符，请查看 fprintd.service 的加载属性"
        )


def inspect_payload(files, install=False):
    trusted_directory(BASE, 0o755 if install else None)
    allowed = set(files) | {f".{name}.mrgf-installing" for name in files}
    if any(item.name not in allowed for item in BASE.iterdir()):
        raise ValueError(f"实验库目录中有本安装包以外的文件  {BASE}")
    for name, data in files.items():
        mode = 0o755 if name in (LIB, "select.sh") else 0o644
        if install:
            put_once(BASE / name, data, mode)
        elif not same_file(BASE / name, data, mode):
            raise ValueError(f"实验文件缺失  {name}")


def arm_record():
    marker = STATE / "armed"
    metadata = marker.lstat()
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
        or stat.S_IMODE(metadata.st_mode) != 0o600
        or metadata.st_size != 48
    ):
        raise ValueError("已有启用记录的类型、大小或权限有误")
    record = marker.read_bytes().decode("ascii")
    match = re.fullmatch(rf"({UUID})\n([0-9]{{10}})\n", record)
    if not match:
        raise ValueError("已有启用记录的格式错误，保留原始记录")
    return match[1], int(match[2])


def outcome():
    if os.path.lexists(STATE / "disabled"):
        return "已撤销。"
    if os.path.lexists(STATE / "slot/used"):
        return "该次名额已占用。可以读取选定调用的报告。"
    if not os.path.lexists(STATE / "armed"):
        return "尚未启用。"
    _, deadline = arm_record()
    remaining = deadline - int(time.time())
    if remaining <= 0:
        return "本次实验已过期。"
    if remaining > 7 * 86400:
        return "系统时钟早于实验启用时间，选择已暂停。"
    return "已就绪。一次冷启动对照有效至 " + time.strftime(
        "%Y-%m-%d %H:%M:%S %Z", time.localtime(deadline)
    )


def install(files):
    if MODEL.read_text().strip() != "MRGF-XX":
        raise ValueError("此安装包适用于 MRGF-XX")
    boot = BOOT.read_text().strip()
    if not re.fullmatch(UUID, boot):
        raise ValueError("读取本次启动标识失败")
    trusted_directory(BASE.parent)
    trusted_directory(DROP.parent)
    check_resolution([NORMAL])
    with state_lock(create=True):
        if os.path.lexists(STATE / "disabled") or os.path.lexists(STATE / "slot/used"):
            print(outcome())
            return
        trusted_directory(STATE / "slot", 0o700)
        same_file(DROP, files[DROP.name], 0o644)  # 先检查已存在的同名配置。
        inspect_payload(files, install=True)
        check_resolution([BASE, NORMAL])
        put_once(DROP, files[DROP.name], 0o644)
        run("/usr/bin/systemctl", "daemon-reload")
        check_loaded()
        if not os.path.lexists(STATE / "armed"):
            deadline = int(time.time()) + 7 * 86400
            put_once(STATE / "armed", f"{boot}\n{deadline}\n".encode("ascii"), 0o600)
        print(outcome())


def disable(files):
    if not os.path.lexists(STATE) and not os.path.lexists(DROP):
        print("未安装本次实验。")
        return
    with state_lock():
        put_once(STATE / "disabled", b"disabled\n", 0o600)
        if ENTRY.is_symlink() and ENTRY.readlink() == BASE / "library.env":
            ENTRY.unlink(missing_ok=True)
        if same_file(DROP, files[DROP.name], 0o644):
            DROP.unlink()
            sync_directory(DROP.parent)
        run("/usr/bin/systemctl", "daemon-reload")
        if str(DROP) in loaded().get("DropInPaths", "").split():
            raise ValueError("systemd 仍加载实验配置，可重试 disable")
        print("已撤销。后续服务调用使用原配置，已记录的实验仍可查看。")


def status(files):
    if not os.path.lexists(STATE):
        if os.path.lexists(DROP):
            raise ValueError("已有同名服务配置，缺少本次实验的状态目录")
        print("未安装本次实验。")
        return
    with state_lock():
        if os.path.lexists(STATE / "disabled"):
            if (
                os.path.lexists(DROP)
                or str(DROP) in loaded().get("DropInPaths", "").split()
            ):
                raise ValueError("选择已停用，服务配置仍待撤回，请重试 disable")
        elif os.path.lexists(STATE / "armed"):
            trusted_directory(STATE / "slot")
            if stat.S_IMODE(STATE.stat().st_mode) != 0o700 or not same_file(
                DROP, files[DROP.name], 0o644
            ):
                raise ValueError("实验状态目录权限或当前服务配置有误")
            inspect_payload(files)
            check_loaded()
        print(outcome())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    if zipfile.is_zipfile(sys.argv[0]):
        actions.add_parser("install", help="安装并启用一次冷启动对照")
        actions.add_parser("status", help="查看启用、过期或占用状态")
        actions.add_parser("disable", help="撤销对照并保留实验记录")
    else:
        packing = actions.add_parser(
            "pack", help="从源码和固定摘要的实验库生成本机安装包"
        )
        packing.add_argument("library", type=Path)
        packing.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.action == "pack":
        pack(args.library, args.output)
        return
    if os.geteuid() != 0:
        raise ValueError("请在本机终端通过 sudo 运行此操作")
    files = payload(sys.argv[0])
    {"install": install, "disable": disable, "status": status}[args.action](files)


if __name__ == "__main__":
    try:
        main()
    except (
        OSError,
        ValueError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
    ) as error:
        raise SystemExit(str(error)) from None
