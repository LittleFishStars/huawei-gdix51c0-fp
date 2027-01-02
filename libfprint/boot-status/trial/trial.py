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
from contextlib import ExitStack, contextmanager
from pathlib import Path

NORMAL = Path("/opt/huawei-mrgf-fprint")
LEGACY_ENTRY = Path("/run/mrgf-fp-status/trial.env")
MODEL = Path("/sys/class/dmi/id/product_name")
BOOT = Path("/proc/sys/kernel/random/boot_id")
SNAPSHOTS = Path("/.snapshots")
MACHINE = Path("/etc/machine-id")
UNIT = "fprintd.service"
LIB = "libfprint-2.so.2"
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"


class Profile:
    def __init__(self, name, drop, digest, *, env_file="library.env", selector_flag=""):
        self.name = name
        self.digest = digest
        self.env_file = env_file
        self.selector_flag = selector_flag
        self.base = Path("/opt") / name
        self.state = Path("/var/lib") / name
        self.entry = Path("/run") / name / "trial.env"
        self.drop = Path("/etc/systemd/system/fprintd.service.d") / drop
        self.names = ("library.env", "select.sh", drop, "report.py")
        if digest is not None:
            self.names = (LIB, *self.names)


V3 = Profile(
    "mrgf-fp-version-trial",
    "75-mrgf-fp-version.conf",
    "dbfaf0cbcd3c57bf4124cdc3010bc2feeae42075fa306a324dad07f0e3a72809",
)
PHASES = Profile(
    "mrgf-fp-version-phases",
    "74-mrgf-fp-version-phases.conf",
    "fd2dc74eb3bcdcb3ca70bea52a134359dbe85d84a614e77dbafcc911e9131619",
    env_file="phases.env",
    selector_flag="--version-phases",
)
RETRY = Profile(
    "mrgf-fp-retry-empty",
    "73-mrgf-fp-retry-empty.conf",
    None,
    env_file="phases.env",
    selector_flag="--retry-empty",
)
COUNTERS = Profile(
    "mrgf-fp-pov-counters",
    "72-mrgf-fp-pov-counters.conf",
    "c4ffd1107c772816dee631572c91cd3860ebe52eaa1546238efc96c87b5fc8e6",
    env_file="counters.env",
    selector_flag="--pov-counters",
)
ACK_FLAGS = Profile(
    "mrgf-fp-ack-flags",
    "71-mrgf-fp-ack-flags.conf",
    "f425ce0c9352f23f3035cda02f9fea65bf567dd3e1f9d37008f469d08fd9fae7",
    env_file="ack-flags.env",
    selector_flag="--ack-flags",
)
EARLY = Profile(
    "mrgf-fp-ack-early",
    "71-mrgf-fp-ack-early.conf",
    None,
    env_file="ack-early.env",
    selector_flag="--ack-early",
)
DROP_ORDER = (EARLY, ACK_FLAGS, COUNTERS, RETRY, PHASES, V3)


def manifest(profile, files):
    return "".join(
        f"{hashlib.sha256(files[name]).hexdigest()}  {name}\n" for name in profile.names
    ).encode("ascii")


def check_library(profile, data):
    if hashlib.sha256(data).hexdigest() != profile.digest:
        raise ValueError(f"实验库 SHA-256 与已验证的 {profile.name} 构建不符")


def pack(profile, library, output):
    here = Path(__file__).resolve().parent
    files = {
        "library.env": (here / profile.env_file).read_bytes(),
        "select.sh": (here / "select.sh").read_bytes(),
        profile.drop.name: (here / profile.drop.name).read_bytes(),
        "report.py": (here.parent / "report.py").read_bytes(),
        "profile": profile.name.encode("ascii"),
    }
    if profile.digest is not None:
        files[LIB] = library.read_bytes()
        check_library(profile, files[LIB])
    files["checksums"] = manifest(profile, files)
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
        profiles = {p.name.encode("ascii"): p for p in DROP_ORDER}
        try:
            profile = profiles[bundle.read("profile")]
        except KeyError:
            raise ValueError("安装包缺少已知的实验版本标识") from None
        if sorted(bundle.namelist()) != sorted(
            (*profile.names, "profile", "checksums", "__main__.py")
        ):
            raise ValueError("安装包文件清单不符")
        files = {name: bundle.read(name) for name in profile.names}
        if profile.digest is not None:
            check_library(profile, files[LIB])
        files["checksums"] = manifest(profile, files)
        if files["checksums"] != bundle.read("checksums"):
            raise ValueError("安装包内容与校验清单不符")
    return profile, files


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
def state_lock(state, create=False, *, shared=False, nonblocking=False):
    trusted_directory(state.parent)
    trusted_directory(state, 0o700 if create else None)
    fd = os.open(state, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        fcntl.flock(fd, mode | fcntl.LOCK_NB if nonblocking else mode)
        yield
    finally:
        os.close(fd)


def read_managed(path, mode):
    metadata = path.lstat()
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
        or stat.S_IMODE(metadata.st_mode) != mode
    ):
        raise ValueError(f"现有文件与本次安装不符  {path}")
    return path.read_bytes()


def same_file(path, data, mode):
    try:
        current = read_managed(path, mode)
    except FileNotFoundError:
        return False
    if current != data:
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


def check_loaded(profile):
    props = loaded()
    drops = props.get("DropInPaths", "").split()
    env = props.get("EnvironmentFiles", "").split()
    # A deployed 75 still expects its optional environment file to be last.
    has_v3 = str(V3.drop) in drops
    suffix = DROP_ORDER[DROP_ORDER.index(profile) :]
    if profile is not V3 and not has_v3:
        suffix = suffix[:-1]
    expected_drops = [p for p in drops if Path(p).name == "70-mrgf-fp-status.conf"]
    if profile is EARLY and len(expected_drops) != 1:
        raise ValueError("缺少唯一的 70 指纹服务配置")
    expected_drops += [str(p.drop) for p in suffix]
    tail = []
    commands = []
    for item in suffix:
        tail.extend((str(item.entry), "(ignore_errors=yes)"))
        selector = (
            "/usr/bin/timeout --kill-after=0.2 1 /usr/bin/bash --noprofile --norc "
            f"{item.base}/select.sh"
        )
        if item.selector_flag:
            selector += f" {item.selector_flag}"
        commands.extend((f"/usr/bin/rm -f -- {item.entry}", selector))
    pre = re.findall(
        r"argv\[\]=([^;]+?) ; ignore_errors=(yes|no) ;", props.get("ExecStartPre", "")
    )
    selected_commands = [(cmd, ignore) for cmd, ignore in pre if cmd in commands]
    writable = {p.removeprefix("-") for p in props.get("ReadWritePaths", "").split()}
    runtime = props.get("RuntimeDirectory", "").split()
    if not (
        props.get("LoadState") == "loaded"
        and props.get("NeedDaemonReload") == "no"
        and [p for p in drops if p in expected_drops] == expected_drops
        and all(item.name in runtime for item in suffix)
        and props.get("RuntimeDirectoryMode") == "0700"
        and props.get("RuntimeDirectoryPreserve") == "no"
        and env[-len(tail) :] == tail
        and all(env.count(str(item.entry)) == 1 for item in suffix)
        and (profile is V3 or env.count(str(V3.entry)) == int(has_v3))
        and all(str(item.state / "slot") in writable for item in suffix)
        and selected_commands == [(cmd, "yes") for cmd in commands]
        and "path=/usr/lib/fprintd ;" in props.get("ExecStart", "")
    ):
        raise ValueError(
            "systemd 加载的指纹服务配置与预期不符，请查看 fprintd.service 的加载属性"
        )


def payload_mode(name):
    return 0o755 if name in (LIB, "select.sh") else 0o644


def inspect_payload(base, files, install=False):
    trusted_directory(base, 0o755 if install else None)
    allowed = set(files) | {f".{name}.mrgf-installing" for name in files}
    if any(item.name not in allowed for item in base.iterdir()):
        raise ValueError(f"实验库目录中有本安装包以外的文件  {base}")
    for name, data in files.items():
        mode = payload_mode(name)
        if install:
            put_once(base / name, data, mode)
        elif not same_file(base / name, data, mode):
            raise ValueError(f"实验文件缺失  {name}")


def arm_record(state):
    marker = state / "armed"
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


def outcome(profile):
    state = profile.state
    if os.path.lexists(state / "disabled"):
        return "已撤销。"
    if os.path.lexists(state / "slot/used"):
        option = {
            V3: "--selected",
            PHASES: "--selected-phases",
            RETRY: "--selected-retry",
            COUNTERS: "--selected-counters",
            ACK_FLAGS: "--selected-ack-flags",
            EARLY: "--selected-ack-early",
        }[profile]
        return f"该次名额已占用。可运行 sudo -- /usr/bin/python3 -I -S -B {profile.base}/report.py {option}。"
    if not os.path.lexists(state / "armed"):
        return "尚未启用。"
    _, deadline = arm_record(state)
    remaining = deadline - int(time.time())
    if remaining <= 0:
        return "本次实验已过期。"
    if remaining > 7 * 86400:
        return "系统时钟早于实验启用时间，选择已暂停。"
    return "已就绪。一次冷启动对照有效至 " + time.strftime(
        "%Y-%m-%d %H:%M:%S %Z", time.localtime(deadline)
    )


def snapshot_journals(number, source):
    """Use a single local, read-only Snapper root without mounting or restoring it."""
    if not re.fullmatch(r"[1-9][0-9]{0,9}", number):
        raise ValueError("请指定正整数根快照编号")
    root = SNAPSHOTS / number / "snapshot"
    for directory in (SNAPSHOTS, root.parent, root):
        trusted_directory(directory)
    if (
        run(
            "/usr/bin/btrfs", "property", "get", "-t", "subvol", str(root), "ro"
        ).strip()
        != "ro=true"
    ):
        raise ValueError("所选根快照未确认只读")
    machine = MACHINE.read_bytes()
    trusted_directory(root / "etc")
    if not re.fullmatch(rb"[0-9a-f]{32}\n", machine) or not same_file(
        root / "etc/machine-id", machine, stat.S_IMODE(MACHINE.stat().st_mode)
    ):
        raise ValueError("根快照缺少本机标识")
    used = root / "var/lib" / PHASES.name / "slot/used"
    journal = root / "var/log/journal" / machine[:-1].decode("ascii")
    for directory in (
        root / "var",
        root / "var/lib",
        used.parent.parent,
        used.parent,
        used,
        root / "var/log",
        journal.parent,
        journal,
    ):
        trusted_directory(directory)
    for field in ("boot", "invocation"):
        if not same_file(used / field, source[f"source-{field}"], 0o600):
            raise ValueError("根快照缺少细分实验回执")
    files = [journal / "system.journal", *sorted(journal.glob("system@*.journal"))]
    for path in files:
        meta = path.lstat()
        if not (
            stat.S_ISREG(meta.st_mode)
            and meta.st_uid == os.geteuid()
            and not meta.st_mode & 0o022
            and re.fullmatch(r"system(?:@[0-9a-f-]+)?\.journal", path.name)
        ):
            raise ValueError("根快照内的系统日志类型、名称或权限有误")
    return files


def verified_empty_boot(journal_files=()):
    # The isolated zipapp contains the same report module as the installed copy.
    from report import require_empty_phases_boot

    return require_empty_phases_boot(journal_files=journal_files)


def completed_receipt(profile, *, disabled_ok=False):
    """Read a complete prior reservation under the owner's shared lock."""
    used = profile.state / "slot/used"
    description = {
        V3: "原版实验",
        PHASES: "细分实验",
        RETRY: "零帧复测",
        COUNTERS: "计数实验",
        ACK_FLAGS: "确认标志实验",
        EARLY: "提前首读实验",
    }[profile]
    if not disabled_ok and os.path.lexists(profile.state / "disabled"):
        raise ValueError(f"{description}已停用，保留原记录，本次复测未启用")
    if not os.path.lexists(used):
        raise ValueError(f"{description}尚未选中启动，保留原名额，本次复测未启用")
    for directory in (profile.state, used.parent, used):
        trusted_directory(directory)
        if stat.S_IMODE(directory.stat().st_mode) != 0o700:
            raise ValueError(f"{description}回执目录权限有误")
    source = {}
    for name, pattern, size in (
        ("boot", UUID, 37),
        ("invocation", r"[0-9a-f]{32}", 33),
    ):
        path = used / name
        meta = path.lstat()
        if not (
            stat.S_ISREG(meta.st_mode)
            and meta.st_uid == os.geteuid()
            and stat.S_IMODE(meta.st_mode) == 0o600
            and meta.st_size == size
        ):
            raise ValueError(f"{description}回执的类型、所有者、权限或长度有误")
        data = path.read_bytes()
        if not re.fullmatch((pattern + "\n").encode("ascii"), data):
            raise ValueError(f"{description}回执格式错误")
        source[f"source-{name}"] = data
    return source


def check_previous_drop(profile):
    trusted_directory(profile.base)
    drop = profile.drop
    meta = drop.lstat()
    if not (
        stat.S_ISREG(meta.st_mode)
        and meta.st_uid == os.geteuid()
        and stat.S_IMODE(meta.st_mode) == 0o644
        and same_file(profile.base / drop.name, drop.read_bytes(), 0o644)
    ):
        raise ValueError("先前实验的服务配置与原件不符")


def retry_source(files, *, check_history, snapshot=None):
    """Read the 74 receipt under its shared lock. Never write to that profile."""
    source = completed_receipt(PHASES)

    # The original manager still owns the older report and selector.
    trusted_directory(PHASES.base)
    library = PHASES.base / LIB
    meta = library.lstat()
    if not (
        stat.S_IMODE(PHASES.base.stat().st_mode) == 0o755
        and stat.S_ISREG(meta.st_mode)
        and meta.st_uid == os.geteuid()
        and stat.S_IMODE(meta.st_mode) == 0o755
    ):
        raise ValueError("细分实验库的类型、所有者或权限有误")
    check_library(PHASES, library.read_bytes())
    if not same_file(PHASES.base / "library.env", files["library.env"], 0o644):
        raise ValueError("缺少细分实验的加载配置")
    check_previous_drop(PHASES)
    check_resolution([PHASES.base, NORMAL])
    if check_history:
        journals = snapshot_journals(snapshot, source) if snapshot is not None else ()
        boot, invocation = verified_empty_boot(journals)
        if (
            boot.encode("ascii") + b"\n" != source["source-boot"].replace(b"-", b"")
            or invocation.encode("ascii") + b"\n" != source["source-invocation"]
        ):
            raise ValueError("细分实验回执与核验的日志不一致")
    return source


def check_saved_source(source, profile=RETRY):
    for name, data in source.items():
        if not same_file(profile.state / name, data, 0o600):
            raise ValueError("复测所依据的原回执记录缺失")


def check_early_library(files):
    # 71 的旧版选择器和报告由原安装包管理，按原清单核对它们。
    base = ACK_FLAGS.base
    trusted_directory(base)
    names = {path.name for path in base.iterdir()}
    expected = {*ACK_FLAGS.names, "checksums"}
    if stat.S_IMODE(base.stat().st_mode) != 0o755 or names != expected:
        raise ValueError("确认标志实验的目录权限或文件清单有误")
    deployed = {
        name: read_managed(base / name, payload_mode(name)) for name in ACK_FLAGS.names
    }
    check_library(ACK_FLAGS, deployed[LIB])
    if deployed["library.env"] != files["library.env"]:
        raise ValueError("提前首读的加载配置与确认标志实验不一致")
    if not same_file(base / "checksums", manifest(ACK_FLAGS, deployed), 0o644):
        raise ValueError("确认标志实验缺少校验清单")
    check_resolution([base, NORMAL])


def counters_source(locks, profile=COUNTERS):
    """Check prior reservations under shared locks without reading old journals."""
    if any(
        os.path.lexists(p) or p.parent.is_symlink()
        for p in (LEGACY_ENTRY, profile.entry)
    ):
        raise ValueError("仍有临时实验环境，请等该次指纹服务结束")
    # Receipts link from the oldest prerequisite to the immediate predecessor.
    required = tuple(reversed(DROP_ORDER[DROP_ORDER.index(profile) + 1 : -1]))
    for older in (*required, V3):
        if os.path.lexists(older.entry) or older.entry.parent.is_symlink():
            raise ValueError("先前实验仍有临时环境，请等该次指纹服务结束")
        if older is V3 and not os.path.lexists(older.state):
            if any(
                os.path.lexists(p) for p in (older.base, older.drop, older.entry.parent)
            ):
                raise ValueError("原版实验状态缺失")
            continue
        locks.enter_context(state_lock(older.state, shared=True, nonblocking=True))
        if older is V3:
            disabled = same_file(older.state / "disabled", b"disabled\n", 0o600)
            if not disabled or os.path.lexists(older.state / "slot/used"):
                completed_receipt(older, disabled_ok=disabled)
            continue
        check_previous_drop(older)
    receipts = []
    for older in required:
        receipt = completed_receipt(older)
        if receipts:
            check_saved_source(receipts[-1], older)
            if any(
                receipt[key] == previous[key]
                for previous in receipts
                for key in receipt
            ):
                raise ValueError("各次实验需要独立的启动和服务调用记录")
        receipts.append(receipt)
    return receipts[-1]


def install(profile, files, *, snapshot=None):
    if snapshot is not None and profile is not RETRY:
        raise ValueError("只有零帧复测包可按编号核对历史快照")
    if MODEL.read_text().strip() != "MRGF-XX":
        raise ValueError("此安装包适用于 MRGF-XX")
    boot = BOOT.read_text().strip()
    if not re.fullmatch(UUID, boot):
        raise ValueError("读取本次启动标识失败")
    base, state, drop = profile.base, profile.state, profile.drop
    trusted_directory(base.parent)
    trusted_directory(drop.parent)
    check_resolution([NORMAL])
    with ExitStack() as locks:
        source = {}
        if profile in (RETRY, COUNTERS, ACK_FLAGS, EARLY):
            # Preserve terminal results even if the source journals have rotated.
            if os.path.lexists(state):
                trusted_directory(state)
                if os.path.lexists(state / "disabled") or os.path.lexists(
                    state / "slot/used"
                ):
                    print(outcome(profile))
                    return
            if profile is RETRY:
                if not os.path.lexists(PHASES.state):
                    raise ValueError("缺少细分实验的状态目录，请先核对原实验")
                locks.enter_context(state_lock(PHASES.state, shared=True))
                source = retry_source(files, check_history=True, snapshot=snapshot)
            else:
                source = counters_source(locks, profile)
                if profile is EARLY:
                    check_early_library(files)
            if same_file(drop, files[drop.name], 0o644):
                # A previous install may have stopped just before daemon-reload.
                # Only recover our own complete deployment, then check the full unit.
                check_saved_source(source, profile)
                inspect_payload(base, files)
            else:
                check_loaded(DROP_ORDER[DROP_ORDER.index(profile) + 1])
        locks.enter_context(state_lock(state, create=True))
        if os.path.lexists(state / "disabled") or os.path.lexists(state / "slot/used"):
            print(outcome(profile))
            return
        trusted_directory(state / "slot", 0o700)
        same_file(drop, files[drop.name], 0o644)  # 先检查已存在的同名配置。
        for name, data in source.items():
            put_once(state / name, data, 0o600)
        inspect_payload(base, files, install=True)
        if profile.digest is not None:
            check_resolution([base, NORMAL])
        put_once(drop, files[drop.name], 0o644)
        run("/usr/bin/systemctl", "daemon-reload")
        check_loaded(profile)
        if not os.path.lexists(state / "armed"):
            deadline = int(time.time()) + 7 * 86400
            put_once(state / "armed", f"{boot}\n{deadline}\n".encode("ascii"), 0o600)
        if profile is RETRY:
            if snapshot is not None:
                print(f"已核对本机只读根快照 {snapshot} 中的回执和系统日志。")
            print("已核对细分实验回执，首次硬复位前后均为 0/0，原始记录已保留。")
        print(outcome(profile))


def disable(profile, files):
    state, drop, entry = profile.state, profile.drop, profile.entry
    if not os.path.lexists(state) and not os.path.lexists(drop):
        print("未安装本次实验。")
        return
    with state_lock(state):
        put_once(state / "disabled", b"disabled\n", 0o600)
        if entry.is_symlink() and entry.readlink() == profile.base / "library.env":
            entry.unlink(missing_ok=True)
        if same_file(drop, files[drop.name], 0o644):
            drop.unlink()
            sync_directory(drop.parent)
        run("/usr/bin/systemctl", "daemon-reload")
        if str(drop) in loaded().get("DropInPaths", "").split():
            raise ValueError("systemd 仍加载实验配置，可重试 disable")
        print("已撤销。后续服务调用使用原配置，已记录的实验仍可查看。")


def status(profile, files):
    state, drop = profile.state, profile.drop
    if not os.path.lexists(state):
        if os.path.lexists(drop):
            raise ValueError("已有同名服务配置，缺少本次实验的状态目录")
        print("未安装本次实验。")
        return
    with state_lock(state):
        if os.path.lexists(state / "disabled"):
            if (
                os.path.lexists(drop)
                or str(drop) in loaded().get("DropInPaths", "").split()
            ):
                raise ValueError("选择已停用，服务配置仍待撤回，请重试 disable")
        elif os.path.lexists(state / "armed"):
            trusted_directory(state / "slot")
            if stat.S_IMODE(state.stat().st_mode) != 0o700 or not same_file(
                drop, files[drop.name], 0o644
            ):
                raise ValueError("实验状态目录权限或当前服务配置有误")
            inspect_payload(profile.base, files)
            check_loaded(profile)
            used = os.path.lexists(state / "slot/used")
            if profile is EARLY and used:
                completed_receipt(profile)
            elif profile in (RETRY, COUNTERS, ACK_FLAGS, EARLY) and not used:
                if stat.S_IMODE((state / "slot").stat().st_mode) != 0o700:
                    raise ValueError("复测名额目录权限有误")
                if profile is RETRY:
                    with state_lock(PHASES.state, shared=True):
                        check_saved_source(retry_source(files, check_history=False))
                else:
                    with ExitStack() as locks:
                        check_saved_source(counters_source(locks, profile), profile)
                        if profile is EARLY:
                            check_early_library(files)
        print(outcome(profile))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    if zipfile.is_zipfile(sys.argv[0]):
        reader = actions.add_parser(
            "report", help="只读本机启动日志，无需安装或读取私有回执"
        )
        reader.add_argument(
            "--boot", type=int, default=0, help="当前启动为 0，上次启动为 -1"
        )
        installer = actions.add_parser("install", help="安装并启用一次冷启动对照")
        installer.add_argument(
            "--snapshot",
            metavar="N",
            help="仅零帧复测可用，从本机编号 N 的只读 Snapper 根快照核对已轮转的系统日志",
        )
        actions.add_parser("status", help="查看启用、过期或占用状态")
        actions.add_parser("disable", help="撤销对照并保留实验记录")
    else:
        packing = actions.add_parser(
            "pack", help="从源码和固定摘要的实验库生成本机安装包"
        )
        variants = packing.add_mutually_exclusive_group()
        packing.set_defaults(profile=V3)
        for profile, help_text in (
            (PHASES, "选择版本查询分阶段诊断库"),
            (COUNTERS, "选择含开机采集计数的独立诊断库"),
            (ACK_FLAGS, "选择记录版本确认标志的独立诊断库"),
        ):
            variants.add_argument(
                profile.selector_flag,
                dest="profile",
                action="store_const",
                const=profile,
                help=help_text,
            )
        packing.add_argument("library", type=Path)
        packing.add_argument("output", type=Path)
        retry = actions.add_parser(
            "pack-after-empty", help="为细分实验首次读到零帧的机器生成一次独立复测包"
        )
        retry.add_argument("output", type=Path)
        early = actions.add_parser(
            "pack-early", help="复用已安装的确认标志实验库，生成一次提前首读对照包"
        )
        early.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.action == "pack":
        pack(args.profile, args.library, args.output)
        return
    if args.action in ("pack-after-empty", "pack-early"):
        pack(RETRY if args.action == "pack-after-empty" else EARLY, None, args.output)
        return
    if args.action == "report":
        from report import main as report_main

        report_main(["--boot", str(args.boot)])
        return
    if os.geteuid() != 0:
        raise ValueError("请在本机终端通过 sudo 运行此操作")
    profile, files = payload(sys.argv[0])
    if args.action == "install" and args.snapshot is not None:
        install(profile, files, snapshot=args.snapshot)
        return
    {"install": install, "disable": disable, "status": status}[args.action](
        profile, files
    )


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
