# 观察 MateBook X Pro MRGF-XX 冷启动时的指纹读头状态

**六次冷启动的首次硬复位前，可用帧数依次为 3、3、0、0、3、0，复位后均为 0。** 第五次运行 72 计数包时，驱动在版本确认包的标志检查处退出。第六次运行 71 时，初始读数为 `0/0`，驱动跳过复位前的版本查询，未取得标志字节。两次都进入等待实时触摸的阶段，原登录请求随后取消。单按电源键完成指纹登录仍待验证。[第六次冷启动实测](report.md#确认标志版冷启动实测) · [第五次冷启动实测](report.md#计数版冷启动实测) · [零帧复测](report.md#零帧后独立复测实测)

实验要判断读头在一次**成功的版本查询之后、硬复位之前**是否仍报告开机采集可用。现有实机记录还缺少这个观察点。实验默认关闭，只接收状态、版本确认和版本应答。指纹图像仍由现有驱动在实时触摸后采集和比对。

用 71 包可直接读取本机的启动记录。末尾的 `0` 表示当前启动，`-1` 表示上一次。后续开机后可按各自回执定位。[按回执查询 71](#观察版本确认包的标志字节) · [按回执查询 72](#可选的一次开机采集计数诊断)

```bash
/usr/bin/python3 -I -S -B "$HOME/.local/share/mrgf-fp-trials/mrgf-ack-flags.pyz" report --boot 0
```

需要对照历史条件时，可查看[首次零帧后的复测](#零帧后复测一次)、[细分诊断](#启用一次细分诊断)和[各类读数的含义](#判读版本查询前后的状态)。

## 提前首读的单次对照

第六次冷启动从固件计时起点到首次状态读数约 24.48 秒，其中引导器耗时 7.904 秒。本机 GRUB 菜单默认选中 `Arch Linux`，等待 5 秒。提前确认默认项可以缩短等待，实际缩短多少以本次报告为准。此对照复用已安装的 71 诊断库，只有独立的控制文件和回执。它不需要修改引导器、登录器或指纹匹配逻辑。[两轮耗时对照](report.md#两轮首读能否说明缓存超时)

保留已用的 71、72、73、74 配置和回执。已有安装包时，直接执行下面的安装命令。安装器核对已部署的库、旧回执及服务配置，登记一次新的对照。

```bash
pkg="$HOME/.local/share/mrgf-fp-trials/mrgf-ack-early.pyz"
sudo -- /usr/bin/python3 -I -S -B "$pkg" install
```

1. 看到 **已就绪** 后，在显示的期限内正常关机，等机器完全关闭。保持与前一次相同的按键方式，用已登记的手指按一下电源键并松开。
2. **只在 GRUB 菜单出现并选中平常的 `Arch Linux` 启动项时，立即按一次回车。** 如果菜单已经过去，让机器正常启动。这个回车只用于提前启动，登录界面无需按回车。
3. 保持读头无接触，等自动指纹请求结束，再用密码进入桌面。记录是否提前确认了菜单、是否有第二次触摸。按新回执查看选中的服务调用。

```bash
sudo -- /usr/bin/python3 -I -S -B /opt/mrgf-fp-ack-early/report.py --selected-ack-early
```

也可用普通账户运行 `python3 -I -S -B "$pkg" report --boot 0` 查看当前启动。新开终端时先按上文设置 `pkg`。用 `sudo -- /usr/bin/python3 -I -S -B "$pkg" status` 查看状态，将 `status` 换成 `disable` 可撤下本次配置并保留回执。安装当次启动、普通重启、缺少关机记录、总线已使用或旧回执不符时均跳过。实验只选中一次，后续服务调用回到常规库。[新服务配置](trial/71-mrgf-fp-ack-early.conf) · [选择条件](trial/select.sh) · [离线验证](report.md#提前首读的对照设计与离线验证)

先核对 `loader` 和 `Estimated time from firmware start to pre-reset record`。如果引导器用时缩短而首读没有提前，时间对照仍缺少预期的变化。若首读有帧，查看 `version` 和 `check`。若首读仍为 `0/0`，驱动跳过复位前版本查询。一次对照只能说明当次的读数，物理按键时刻和样本来源仍需单独验证。

若需自行制包，在实验分支的仓库根目录执行以下命令。该包复用 71 的已部署库，无需编译。

```bash
umask 077
mkdir -p -- "$HOME/.local/share/mrgf-fp-trials"
python3 -I -S -B libfprint/boot-status/trial/trial.py pack-early \
    "$HOME/.local/share/mrgf-fp-trials/mrgf-ack-early.pyz"
```

## 观察版本确认包的标志字节

72 的 `check=ack-flags` 表明确认包已经通过长度、校验和、命令字和回显检查。它只记录了标志与预期的 `0x07` 不同。独立的 71 包遇到相同条件时，将实际字节写在这条检查记录的 `observed` 字段，随后仍以 `version=ack-invalid` 结束探测。若首次状态就是零帧，驱动照常跳过版本查询，本次就没有标志可读。两种结果都与指纹身份判定分开。[实测时间线](report.md#计数版冷启动实测) · [版本查询](before-reset.h)

本机的 71 名额已用。重复安装或再次关机不会重跑。以下安装步骤适用于尚未用过 71 且保留了已完成的 72、73、74 实验的机器。安装器核对旧回执与已加载的配置后，在当前启动登记下一次实验。

```bash
pkg="$HOME/.local/share/mrgf-fp-trials/mrgf-ack-flags.pyz"
sudo -- /usr/bin/python3 -I -S -B "$pkg" install
```

看到 **已就绪** 后，在显示的七天期限内正常关机，等机器完全关闭。用已登记手指按一次电源键，松开后保持读头无接触。等登录界面的自动请求结束，再用平常的方式进入桌面。若有第二次触摸，解读时请注明。下面的命令按 71 回执定位选中的那一次服务调用。

```bash
sudo -- /usr/bin/python3 -I -S -B /opt/mrgf-fp-ack-flags/report.py --selected-ack-flags
```

使用普通账户运行 `python3 -I -S -B "$pkg" report --boot 0` 可读当前启动的可见记录。报告时间线只列出 `check=ack-flags`，在同一进程和服务调用中核实完整的前后状态与失败顺序后，才在结论中显示实际字节。再次打开终端时需先按上文设置 `pkg`。

需要查看就绪或占用状态时运行 `sudo -- /usr/bin/python3 -I -S -B "$pkg" status`。要在实验前或实验后撤下 71 的服务配置，运行 `sudo -- /usr/bin/python3 -I -S -B "$pkg" disable`。已经使用的名额保留原回执。

安装当次启动、普通重启、关机记录不明、开机已满 90 秒或总线已使用时均跳过。71 只选择首次符合条件的调用。若状态锁暂时被占用，脚本保留名额。写入回执后，即使发布环境失败，后续调用也会回到常规驱动。[71 服务配置](trial/71-mrgf-fp-ack-flags.conf) · [选择条件](trial/select.sh) · [离线验证](report.md#确认包标志的独立验证)

## 可选的一次开机采集计数诊断

仅当打算在今后一次关机开机时记录[六项额外字段](#构建和检查)，才需要启用 72。它带有独立的细分库、服务配置和回执。旧日志里没有这些计数，启用后仍依靠实时触摸完成常规指纹比对。

安装前保留原来的 73、74 配置及其已占用的回执。[安装器](trial/trial.py)核对两次记录的关联和独立性，检查旧版 v3 的状态，遇到待用名额、记录冲突或已有临时实验环境时停止。无需提供历史快照。安装只重载服务配置，不启动指纹服务。

```bash
sudo -- /usr/bin/python3 -I -S -B "$HOME/.local/share/mrgf-fp-trials/mrgf-pov-counters.pyz" install
```

显示“已就绪”后，可等到七天内下一次正常关机。等机器完全关机后，用已登记手指按一次电源键并松开。等自动请求结束，期间保持读头无接触。按平常方式进入桌面，记录是否有第二次触摸。以下命令仅查看这次选中的调用，报告隐藏启动和服务调用标识。

```bash
sudo -- /usr/bin/python3 -I -S -B /opt/mrgf-fp-pov-counters/report.py --selected-counters
```

安装当次启动、普通重启、关机证据不明、开机已满 90 秒或 Linux SPI 消息计数非零时跳过。选择脚本先持久记录名额，再发布临时环境。即使中断发生在这两步之间，也不会重试。`mrgf-fp-pov-counters environment published` 只确认环境已发布，还需核对同一次调用的驱动记录。旧格式的状态不作为 72 的计数结果。

用 `status` 查看状态。需要撤销时单独运行 `disable`，它只撤下 72 配置，保留已有回执。重复安装沿用原截止时间，已撤销或已占用的名额不会重新启用。[72 服务配置](trial/72-mrgf-fp-pov-counters.conf) · [隔离验证](report.md#独立计数包的离线验证)

```bash
sudo -- /usr/bin/python3 -I -S -B "$HOME/.local/share/mrgf-fp-trials/mrgf-pov-counters.pyz" status
```

```bash
sudo -- /usr/bin/python3 -I -S -B "$HOME/.local/share/mrgf-fp-trials/mrgf-pov-counters.pyz" disable
```

## 零帧后复测一次

适用于仍保留 74 细分诊断配置、驱动库、回执和系统日志的 `MRGF-XX`。已有复测包时，在本机终端执行下列命令。它会核对 74 回执和日志，符合条件才创建独立的 73 配置。无需先单独读取回执。

```bash
sudo -- /usr/bin/python3 -I -S -B "$HOME/.local/share/mrgf-fp-trials/mrgf-retry-empty.pyz" install
```

1. **只在显示“已就绪”后关机。** 若显示“已占用”，直接查看下方报告。若提示旧回执、服务配置或日志有误，保留当前启动，先按[原细分诊断说明](#启用一次细分诊断)核对原因。
2. 在显示的七天期限内，从桌面选择**关机**，等机器完全关机。用已登记的手指按一下电源键并松开。等自动指纹请求结束，期间不要再次触碰读头。若还在登录界面，用密码进入桌面。
3. 读取复测选中的那一次 `fprintd` 调用。报告按独立回执定位，即使之后又重启过也可查询。若第二次触碰了读头，请在记录结果时注明。

```bash
sudo -- /usr/bin/python3 -I -S -B /opt/mrgf-fp-retry-empty/report.py --selected-retry
```

查看当前状态时运行 `status`。需要撤销时运行 `disable`，它只撤下 73 配置，保留回执。重复安装沿用原截止时间，已占用或已撤销的名额不会重新启用。

```bash
sudo -- /usr/bin/python3 -I -S -B "$HOME/.local/share/mrgf-fp-trials/mrgf-retry-empty.pyz" status
sudo -- /usr/bin/python3 -I -S -B "$HOME/.local/share/mrgf-fp-trials/mrgf-retry-empty.pyz" disable
```

[选择脚本](trial/select.sh)会跳过安装当次启动、普通重启、关机记录不明确、开机已满 90 秒或 SPI 已有消息的情况。它核对原回执与借用库，避开其他诊断环境，先持久记录这一次名额，再发布临时环境。占用后即使诊断失败，也不会自动重试。下一次服务调用按原配置选择驱动。[73 服务配置](trial/73-mrgf-fp-retry-empty.conf) · [复测依据与验证范围](report.md#零帧复测的依据和验证范围)

仅在尚无复测包时，从实验分支的仓库根目录自行制包。包内只有控制文件，复用已安装并通过固定摘要校验的 74 细分库，无需重新编译。

```bash
dest="$HOME/.local/share/mrgf-fp-trials"
mkdir -p -m 700 -- "$dest"
(umask 077 && /usr/bin/python3 -I -S -B libfprint/boot-status/trial/trial.py pack-after-empty "$dest/mrgf-retry-empty.pyz")
```

### 旧日志已轮转时核对只读快照

若当前系统日志已缺少原冷启动，可用本机 Snapper 的只读 Btrfs 根快照。选取**原细分诊断结束后、旧日志清理前**的快照。快照必须同时包含当时的系统日志和 74 回执。只在尚未安装 73 时使用下面的准备流程。两种安装方式共用同一个复测名额。

已有支持 `--snapshot` 的包时跳过制包步骤。自行制包时，从本分支仓库根目录执行一次，保留早期的包。

```bash
dest="$HOME/.local/share/mrgf-fp-trials"
mkdir -p -m 700 -- "$dest"
(umask 077 && /usr/bin/python3 -I -S -B libfprint/boot-status/trial/trial.py pack-after-empty "$dest/mrgf-retry-empty-snapshot.pyz")
```

在本机终端查看只读标志和时间，按提示输入对应的正整数编号。

```bash
snapper -c root list --columns number,date,read-only,cleanup
read -r -p '只读根快照编号 ' snapshot
pkg="$HOME/.local/share/mrgf-fp-trials/mrgf-retry-empty-snapshot.pyz"
sudo -- /usr/bin/python3 -I -S -B "$pkg" install --snapshot "$snapshot"
```

安装器核对只读属性、本机标识和两份回执，只从所选快照的系统日志验证关机和驱动记录。缺少证据时请保留当前启动。**看到“已就绪”后**，按上面的关机步骤测试并读取 `--selected-retry`。查看状态或撤销时，使用同一份安装包的 `status` 或 `disable`。这两项操作和后续启动都不再读取快照。整个流程无需回滚或复制系统日志。[归档回放验证](report.md#归档回放验证)

## 构建和检查

在 Arch Linux x86_64 上按 [PKGBUILD](../PKGBUILD) 准备构建和测试依赖，另需 Git、curl、GNU patch、GCC 及其 ASan 和 UBSan 运行库。用普通用户从仓库根目录运行，输出目录须尚未创建。

```bash
work=$(mktemp -d)
bash libfprint/boot-status/build.sh "$work/build"
```

[构建脚本](build.sh) 校验两份固定版本的源码，应用项目补丁和[观察补丁](observe.patch)，在 `$work/build` 下生成 `libfprint-2.so.2`。脚本不安装库或访问读头。离线重建可将 `FP_ARCHIVES` 设为存放上次构建的 `exact.tar.gz` 和 `source.tar.gz` 的目录绝对路径。

构建还会用合成数据检查开机候选帧的长度、类型、校验、解码方向和原 Chicago 比对路径。该测试独立编译。要在上一步的构建目录中单独复跑六组测试，执行以下命令。输出应从 `ok 1 /pov/boundaries` 到 `ok 6 /pov/driver-path`。[候选帧验证结果](report.md#开机候选帧的离线验证)

```bash
python3 -I -S -B libfprint/boot-status/test-pov-frame.py \
    "$work/build/src/libfprint/drivers/gdix51c0" "$work/build"
```

在同一个 shell 可按需构建独立的诊断版本。这些构建使用相同的设备读写、等待预算和协议校验条件。各安装包按独立的固定摘要核对库。

```bash
bash libfprint/boot-status/build.sh --version-phases "$work/version-phases"
bash libfprint/boot-status/build.sh --pov-counters "$work/pov-counters"
bash libfprint/boot-status/build.sh --ack-flags "$work/ack-flags"
```

`--pov-counters` 只在已通过校验的 22 字节 v4 状态行末追加六个数值，不追加查询。按[公开解析器的字段布局](https://github.com/lexakimov/goodix51c0_spi-reversing/blob/6fbad93d56bce76a84acd630e49eec4cabe11f50/parse_mcu_state.py#L11-L55)，`procedure` 是开机采集流程值，`touch_accident` 取疑似意外触摸计数的低七位，`up_stop` 和 `down_stop` 是系统启动和关机相关的停止计数，`sensor_timeout` 和 `master_timeout` 是传感器数据中断和主机通信相关的超时计数。本机各值何时累加、清零或跨复位保留仍待实测。旧日志没有这些值。任何一个值都不足以确认采集时间、样本来源或身份。

自行制包时，按需要在相应构建完成后运行对应的命令。已有同名文件时制包器会停止。

```bash
umask 077
mkdir -p -- "$HOME/.local/share/mrgf-fp-trials"
python3 -I -S -B libfprint/boot-status/trial/trial.py pack --pov-counters \
    "$work/pov-counters/libfprint-2.so.2" "$HOME/.local/share/mrgf-fp-trials/mrgf-pov-counters.pyz"
python3 -I -S -B libfprint/boot-status/trial/trial.py pack --ack-flags \
    "$work/ack-flags/libfprint-2.so.2" "$HOME/.local/share/mrgf-fp-trials/mrgf-ack-flags.pyz"
```

构建会运行[状态解析测试](test-boot-status.c)、[复位前查询测试](test-before-reset.c)、[执行真实启动探测函数的模拟总线测试](test-version-probe.py)、[模拟日志测试](test-report.py)、[单次选择测试](trial/test-select.py)、[安装和撤销测试](trial/test-manage.py)及 Meson 的 `unit-tests`、`data` 套件。模拟总线除合成报文外，还使用公开记录中的版本确认和回复样例。日志测试只需 Python 3.10 及以上版本，可以单独运行。[公开报文样例](https://github.com/lexakimov/goodix51c0_spi-reversing/blob/6fbad93d56bce76a84acd630e49eec4cabe11f50/PROTOCOL.md#L248-L291)

```bash
python3 -I -S -B libfprint/boot-status/test-report.py
```

## 选择观察方式

| 首次启动的 `fprintd` 进程环境 | 诊断产生的额外设备通信 |
| --- | --- |
| 未设置 `MRGF_BOOT_STATUS=1` | 无，诊断关闭。 |
| 仅设置 `MRGF_BOOT_STATUS=1` | 无，记录正常流程在硬复位后、传感器软件复位前收到的状态，兼容 v1。 |
| 同时设置 `MRGF_BOOT_STATUS=1` 和 `MRGF_BOOT_BEFORE_RESET=1` | 符合条件时，硬复位前额外发送一次 NOP 前缀和一次 MCU 状态请求。 |
| 同时设置 `MRGF_BOOT_STATUS=1` 和 `MRGF_BOOT_BEFORE_RESET=version` | v3。进程第一次进入 `boot_probe` 时，若操作为验证或识别，先查询状态。只有机型、芯片、有效位和可用帧数均符合条件，才查询一次固件版本，成功后再查询一次状态。 |

[复位前查询](before-reset.h)要求 DMI 产品名为 `MRGF-XX`、开机未满 90 秒且 SPI 和 IRQ 句柄可用。开始和每次写入前均检查 IRQ。驱动先读 4 字节报头，并校验类型和该步骤要求的确切长度。状态应答为 26 字节，由[共用解析器](boot-status.h)核验命令、校验和、格式版本和芯片标识。三次通信共享 200 毫秒的软件预算，内核调用阻塞时实际耗时可能更长。

v3 要求固件版本命令在同一次高电平中断中返回 6 字节确认和 26 字节版本应答，并核验 `GF_HC460SEC_APP_`、五位十进制版本及末尾 NUL。版本日志只记成功或失败原因。首次复位如果发生在预热、芯片检查、登记或前一个动作的清理期间，本进程的实验即结束。在途操作取消、超时、传输不完整或应答有误，均停止额外查询。取消时，驱动完成正常复位收尾后向上层报告取消。其余诊断错误交回常规初始化。[已知版本应答格式](https://github.com/lexakimov/goodix51c0_spi-reversing/blob/6fbad93d56bce76a84acd630e49eec4cabe11f50/PROTOCOL.md#L248-L291)

## 启用一次细分诊断

已有 `mrgf-v3-phases.pyz` 时，在本机终端安装。看到 **已就绪** 后，在显示的期限内从桌面选择 **关机**，等机器完全关机。用已登记的手指按一次电源键并松开，等登录界面的自动指纹请求结束，期间保持读头无接触，再用密码进入桌面。

```bash
sudo /usr/bin/python3 -I -S -B "$HOME/.local/share/mrgf-fp-trials/mrgf-v3-phases.pyz" install
```

进入桌面后，可用下面的命令读取这次选中的启动和 `fprintd` 调用。若有第二次触摸，解读结果时应一并注明。若还没有选中调用，报告会提示回执的状态。

```bash
sudo /usr/bin/python3 -I -S -B /opt/mrgf-fp-version-phases/report.py --selected-phases
```

同一个包的 `status` 查看就绪、过期或已占用状态，`disable` 撤下本次配置并保留回执。安装当次启动、普通重启和缺少关机记录时都会跳过。原 v3 名额待用、状态不完整、已有实验环境，或原 v3 在本次启动刚被选中时，细分诊断留待以后。两份回执因此分属不同启动。查看或撤销原 v3 时，请使用当时交付的原包。[细分服务配置](trial/74-mrgf-fp-version-phases.conf) · [选择条件](trial/select.sh)

一次开机期间系统日志可能多次轮转。细分诊断会在本机保留的活动系统日志和所有 `system@*.journal` 归档中定位上一启动，要求 PID 1 恰有一条完成的 `poweroff.target` 记录。证据缺失、出现重启记录、记录重复或查询超时时，脚本会在占用名额之前退出。[日志轮转实测](report.md#日志轮转后的关机记录)

```bash
sudo /usr/bin/python3 -I -S -B "$HOME/.local/share/mrgf-fp-trials/mrgf-v3-phases.pyz" status
sudo /usr/bin/python3 -I -S -B "$HOME/.local/share/mrgf-fp-trials/mrgf-v3-phases.pyz" disable
```

自行制包时，在完成细分构建的 shell 中执行以下命令。安装包内含库、选择脚本、报告和对应服务配置。

```bash
dest="$HOME/.local/share/mrgf-fp-trials"
mkdir -p -- "$dest"
python3 -I -S -B libfprint/boot-status/trial/trial.py pack --version-phases \
    "$work/version-phases/libfprint-2.so.2" "$dest/mrgf-v3-phases.pyz"
```

## 启用一次 v3 冷启动对照

已收到本机安装包时，直接执行下面的安装命令。需要自行制包时，先在上面完成构建的同一个 shell 中运行以下三行。[安装包源码](trial/trial.py)

```bash
dest="$HOME/.local/share/mrgf-fp-trials"
mkdir -p -- "$dest"
python3 -I -S -B libfprint/boot-status/trial/trial.py pack "$work/build/libfprint-2.so.2" "$dest/mrgf-v3.pyz"
```

在本机终端安装。安装器核对库摘要和动态加载路径，只重载 systemd 配置。在确认服务已加载本次配置后，才写入启用记录。

```bash
sudo /usr/bin/python3 -I -S -B "$HOME/.local/share/mrgf-fp-trials/mrgf-v3.pyz" install
```

1. 看到 **已就绪** 后，在显示的七天期限内从桌面选择 **关机**。等机器完全关机。
2. 用已登记的手指按一下电源键，松开后保持读头无接触。等登录界面的自动指纹请求结束，再用密码进入系统。若有第二次触摸，请记下。
3. 在桌面打开终端读取选中调用的结果。报告按已占用名额的启动标识和服务调用标识定位，稍后查看仍能找到同一组读数。

```bash
sudo /usr/bin/python3 -I -S -B /opt/mrgf-fp-version-trial/report.py --selected
```

`status` 显示是否就绪、过期或已占用。需要提前撤销时运行 `disable`，它会撤下实验服务配置，保留占用记录供复查。

```bash
sudo /usr/bin/python3 -I -S -B "$HOME/.local/share/mrgf-fp-trials/mrgf-v3.pyz" status
sudo /usr/bin/python3 -I -S -B "$HOME/.local/share/mrgf-fp-trials/mrgf-v3.pyz" disable
```

[服务配置](trial/75-mrgf-fp-version.conf)给这次实验分配独立的运行目录。[选择脚本](trial/select.sh)要求上一轮明确关机、本次开机未满 90 秒、读头 SPI 消息数为零，且文件通过校验。普通重启、安装所在的这一次启动或缺少关机日志都会跳过。满足条件后，脚本先持久写入名额，再发布实验环境。即使服务重试或实验应答失败，已用名额也会保留。下一次服务调用会选回常规驱动。重复安装保留原截止时间和名额状态。v1/v2 的两次名额已用完。

## 判读版本查询前后的状态

| 同一服务进程在首次硬复位前的记录 | 对下步开发的意义 |
| --- | --- |
| `pre` 有效且可用数大于零，`version=ok`，`after-version` 仍有效且有可用帧 | 状态跨过了一次完整的正常通信。下一处需要验证的是标准会话就绪之后，读头是否仍报告有效并能递交带开机标记的帧。 |
| `pre` 有效且有可用帧，`version=ok`，`after-version` 已无可用帧或有效位清零 | 状态在硬复位之前已经发生变化。这个区间包含前一次查询、版本往返、再次查询和时间流逝，具体原因仍待区分。 |
| `pre` 有效且有可用帧，`check=ack-flags`，`version=ack-invalid` | 版本确认包标志与 `07` 不符。驱动未读版本回复，也没有复位前的第二次状态读数。[计数版实测](report.md#计数版冷启动实测) |
| `pre` 有效且有可用帧，`version=invalid`，接着出现 `before-reset`、`state=v4` | 版本查询失败，缺少复位前的第二次读数。报告可单列常规初始化时的 `state`。[较早的 v3 实测](report.md#v3-冷启动实测) |
| `pre=v4` 有效位为 0 或可用数为 0，随后依次出现 `before-reset` 和可解析的 `state=v4` | 驱动跳过复位前版本查询。报告分别列出复位前和常规初始化时的有效位与可用帧数。 |
| 其余情况，包括读状态出错、版本查询超时或复查失败 | 此次没有完整的复位前对照，报告保留未知结论。 |

在实验分支的仓库根目录运行 `python3 -I -S -B libfprint/boot-status/report.py --boot 0`，即可用新版报告解读已保存的本次日志。换成 `--boot -1` 查看上一次。部分早期安装包中的旧报告会列出同样的原始标记，遇到初始读数 `0/0` 时结尾仍显示 `comparison unknown`。[首次硬复位前读到零帧的实测](report.md#首次硬复位前读到零帧)

新版 `--boot` 同时支持旧状态和带完整六项计数的状态。同一序列混用两种格式时不做对照。若同一启动有唯一一条可识别的 PID 1 启动耗时记录和明确的 v4 首读，报告将固件、引导器耗时与 Linux 首读时刻相加。这个估算从固件计时起点算起，物理按键时刻未知。缺项、重复或不支持的时间格式会省略估算，当前只识别指定英文秒和毫秒格式。`greeter-session-cancelled` 只表示登录器收到了取消会话的成功答复，不说明后续登录方式。

这些读数只涉及 MCU 声明的状态。若以后要区分本次按键采集与上次残留，可在独立安排的实验中对照裸指按键和无皮肤接触的按键。未登记的手指也可能产生有效采集，需留给身份比对时作阴性对照。最终验收需要有依据地将合格帧关联到本次启动，并由现有匹配器用已登记与未登记的手指分别得到匹配与未匹配。

## 已结束的 v1/v2 实机对照

[单次选择脚本](once/select.sh)专用于已有 `mrgf-fp-status` 配置且已用掉第一次机会的机器。[服务配置](once/70-mrgf-fp-status.conf)沿用原来的运行目录、可写目录和一秒预检查超时。构建脚本不会部署这些文件。版本目录为 `/opt/mrgf-fp-status/before-reset`，其中的库、[环境文件](once/library.env)、选择脚本和服务配置由管理员管理，并使用独立的校验清单。原目录、常规驱动与原截止时间均保留。

脚本核验启动标识、机型、原期限、两份校验清单和上一轮系统日志。只有上次明确请求关机、本次启动未满 90 秒且 SPI 消息计数仍为零时，才会尝试占用 `runs/second` 并发布临时环境。重启、退出证据缺失或矛盾、停用标记、检查失败均保留常规登录。占用发生在加载之前，之后即使查询失败也不会自动再试。服务退出时 systemd 清理临时环境。提前停用可创建 `/opt/mrgf-fp-status/disabled`，该标记只影响后续选择。

为限制登录期间的磁盘读取，预检查仅打开当前系统日志和最近轮转的一份归档，用本次启动标识向前定位一次启动。若开机时日志尚未落盘或两份日志都没有覆盖关机记录，脚本会跳过对照，保留名额。事后运行的报告工具仍可从完整日志查询历史。

离线测试只使用临时文件和模拟的系统日志，不读取设备、不占用真实次数。

```bash
python3 -I -S -B libfprint/boot-status/once/test-select.py
```

## 查看一次冷启动的记录

只有在复位前诊断已单独启用后，才适合做同一次启动的对照。完整关机后，用已登记手指按一下电源键并松开。随后保持读头无接触，等自动验证结束。如需进入系统查看结果，可使用密码。无需通过第二次启动拼接读数。

在有权读取系统日志的账户中运行[报告工具](report.py)。第一条查看当前启动，第二条查看上次启动。

```bash
python3 -I -S -B libfprint/boot-status/report.py
python3 -I -S -B libfprint/boot-status/report.py --boot -1
```

## 解读记录

报告显示上一次 systemd 退出请求和本次启动前 120 秒内可见的事件。`poweroff requested` 表示系统收到关机请求，仍需本人确认机器已关机。`reboot requested` 对应重启。若有 Noctalia 的启动记录，`conversation-accepted` 仅说明登录器接受了这次认证。

| 事件 | 含义 |
| --- | --- |
| `mrgf-boot-v2 pre=v4` | 额外查询在首次硬复位前获得了符合格式的状态。 |
| `stage=before-reset` | 驱动即将执行首次硬复位。该标记早于引脚操作。 |
| `state=v4` | 硬复位后正常初始化收到了符合格式的状态。 |
| `stage=verify-wait` | 验证流程进入等待实时触摸的阶段。 |
| `stage=contact` | 驱动检测到接触，尚未报告匹配结果。 |

`pov_valid` 是开机采集有效标志，`available` 是可用帧计数。`pov_count` 是独立的 POV 计数字段，在可用帧为零时也可能为正。`captures` 和 `cleared` 分别是开机采集和清除计数，`wake_fp` 和 `wake_ec` 是唤醒来源标志。这些字段仅用于比较启动行为。

`skipped` 表示前置条件未满足，`busy` 表示请求尚未发完时 IRQ 已经拉高，`io` 表示输入输出失败或短传输，`timeout` 表示软件预算耗尽，`header` 表示报文外层头部不符。状态查询的 `invalid` 表示内层报文检查失败。版本查询的 `invalid` 还包括确认包后读到 IRQ 已低。`unsupported` 表示版本或芯片不适用，`interrupted` 表示首次状态返回前又发生了复位。

可选构建的 `version=ack-invalid` 表示确认包的内层解析或字段检查失败，`version=irq-low` 表示确认包通过后采样到 IRQ 已低，`version=reply-invalid` 表示版本回复的内层解析或命令、长度检查失败。原安装包仍使用统称 `invalid`。仓库中的新版报告可以直接判读原有日志。

细分构建在包校验失败处先记 `check`，再记对应的 `version`。两条事件属于同一进程、同一次服务调用，且在驱动记录中相邻时，报告才解释具体检查项。只有阶段标签的旧诊断记录仍可用于判断阶段。

| `check` | 首个未通过的检查 |
| --- | --- |
| `ack-length` / `reply-length` | 内层声明长度与本步骤要求的长度不符。外层报头和定长读取此前均已通过。 |
| `ack-checksum` / `reply-checksum` | 内层声明长度符合要求，严格包校验和未通过。 |
| `ack-command` / `reply-command` | 确认包命令字应为 `B0`，版本回复命令字应为 `A8`。 |
| `ack-echo` | 确认包的回显与本次版本请求的命令字不符。 |
| `ack-flags` | 确认包标志与探测要求的 `07` 不符。旧版只知道该项失败。71 在同一记录的 `observed` 字段附上实际字节。 |

一份包若有多项差异，只报告按表中顺序最先失败的一项。`irq-low` 表示两包之间一次 GPIO 采样读到低电平，物理短读仍记 `io`。两者都没有包字段 `check`。版本字符串的家族、数字或结尾不符仍归入 `unsupported`。

报告只比较同一启动、同一进程和同一服务调用中的一组有序记录。v2 对照依次检查 `pre`、`before-reset`、`state`。v3 的复位前对照还要求出现 `version=ok` 和位于复位标记前的 `after-version`。必要记录缺失、重复或乱序时，比较结果为未知。v2 的 `pov_valid=1->0` 表示有效位在两个观察点之间消失，期间还经过状态查询、硬复位、等待和版本交互。`0->0` 只说明两个观察点的有效位都为零。身份及样本来源仍需另外验证。

实现依据见[固定版本的驱动](https://github.com/snikulin/libfprint-goodix-spi/tree/ddd4843bc4978c5d77f6d1ae49cce4ddad718de4)、[同款读头的状态布局](https://github.com/lexakimov/goodix51c0_spi-reversing/blob/6fbad93d56bce76a84acd630e49eec4cabe11f50/PROTOCOL.md#L333-L377)和[公开解析器](https://github.com/lexakimov/goodix51c0_spi-reversing/blob/6fbad93d56bce76a84acd630e49eec4cabe11f50/parse_mcu_state.py)。
