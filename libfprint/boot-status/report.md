# MateBook X Pro MRGF-XX 的开机指纹如何交给驱动

**三次取得复位前读数的冷启动中，前两次报告有 3 帧可用，第三次报告 0 帧。** 第二次的复位前版本查询返回 `invalid`。第三次在首次硬复位前就读到 `pov_valid=0 available=0`，驱动跳过版本查询，进入常规初始化。开机帧能否保留到版本查询成功之后并用于身份匹配，仍待验证。[v3 冷启动实测](#v3-冷启动实测) · [首次硬复位前读到零帧](#首次硬复位前读到零帧)

与本机硬件 ID 匹配的 Windows 驱动先查询状态，待设备与会话就绪后主动请求开机帧。Linux 目前使用随后触摸产生的新样本完成身份比对。

## 证据来自哪里

微软更新目录列出以下三份华为发布的 Goodix FP 驱动，均属 `1.1.142` 系列。安装信息中的 ACPI 硬件 ID 与这款 SPI 读头匹配。目录没有确认具体笔记本的出厂驱动版本。这里按修订号区分样本。

| 修订号及目录条目 | 驱动日期 | CAB 的 SHA-256 |
| --- | --- | --- |
| [8](https://www.catalog.update.microsoft.com/ScopedViewInline.aspx?updateid=11a75212-a244-47e1-af2e-bf426d77d59a) | 2022-04-22 | `116496fed43cefd05a80ea9dc8fedd11d2621b968bca8d210599e33a45ae249c` |
| [9](https://www.catalog.update.microsoft.com/ScopedViewInline.aspx?updateid=b83cb1ff-248a-4b9c-b817-93288ef7d296) | 2022-04-28 | `ec178179c5970f98a9acb8f78634e468e1039f38413dc7d21c279ff41d75dc9a` |
| [16](https://www.catalog.update.microsoft.com/ScopedViewInline.aspx?updateid=8ce2c757-e367-465a-9339-ebdf4f8f12b1) | 2023-04-07 | `0202a167955e93dca089f3a7675ac0222a642b416e369df1f7bef2c023ebdc79` |

复核步骤为核对目录中的包大小和摘要，检查安装信息中的 `DriverVer`、设备匹配项、UMDF 版本和签名者元数据，然后对照三版 AMD64 驱动库的控制流。未执行安装程序或驱动，也未做完整的 Authenticode 信任链验证。三版均以 `FxDriverEntryUm` 为入口。用 Ghidra 12.2 静态分析修订 16，用 PE 节表和 Capstone 交叉核对三版的路径、条件及时间单位。下文位置均为修订 16 的相对虚拟地址（RVA），该驱动库 SHA-256 为 `e2dc50b7d2ade447465e5ea868b398c5da848ab36a7e3ae31e16e49e49194bf2`。

## 关机前的通知是否必需

[汇顶专利图 7、图 8](https://patents.google.com/patent/CN113392390B/zh)描述了关机前通知 MCU、按键采集、开机后再比对的设计。[华为专利图 4、图 5](https://patents.google.com/patent/CN111125664A/zh)还分别讨论了指纹模组和主板嵌入式控制器（EC）暂存的方案。量产机的具体行为要结合型号分支判断。

1. `GetCurrentFingerprintHardwareID`（`0x17514`）将本机的 ACPI 标识归入类型 `0x12`（`0x17b70`）。同一驱动库还处理其他型号，类型 `4` 对应另一款 USB 设备。
2. `MilanEvtDeviceD0Exit`（`0x19eb0`）清理主机端开机图像缓存并挂起工作线程。调用电源通知的条件为类型 `4` 且系统动作是睡眠或休眠（`2` 或 `3`）。本机类型和完整关机动作（`4` 或 `6`）均不满足。回调末尾 `0x1a485` 的硬复位对应重启（`5`）且类型不为 `4`。
3. `MilanEvtDeviceReleaseHardware`（`0x1bb70`）关闭 SPI 后调用的动作 `10` 更新内部状态。发送 PC 电源状态对应动作 `14`。两者在 `device_action`（`0x6949c`）有不同分支。

这些回调的证据降低了“Linux 关机时漏发一条必须的电源通知”的优先级。固件、EC、平台电源管理或其他路径仍可能提前做准备。关机前用户态服务已退出这一点，单独看不足以判定采集是否启用。

系统动作按微软的 [WdfDeviceGetSystemPowerAction](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/wdfdevice/nf-wdfdevice-wdfdevicegetsystempoweraction) 和 [POWER_ACTION](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/wdm/ne-wdm-power_action) 核对。函数表索引见 [UMDF 2.15](https://github.com/microsoft/Windows-Driver-Frameworks/blob/b6191d9543441329154da32f7ab9bdd97228dd3c/src/publicinc/wdf/umdf/2.15/wdffuncenum.h#L66)。

## 开机后先查什么

`PrepareHardware`（`0x1a4e0`）打开 GPIO 资源。所查的资源打开路径没有显式复位脉冲，静态分析也看不到 BIOS 和引脚的实际波形。

`D0Entry`（`0x19c60`）启动初始化线程 `InitThread`（`0x18160`）。正常路径从 `0x184a9` 进入快速检查 `_QucikCheckMCU`（驱动原拼写，`0x242f8`），按条件检查版本、发送驱动状态，并在 `0x244de` 调用 `GetMcuState`（`0x63a80`）。这早于 `0x187c4` 的 `_DeviceInit` 调用。状态查询前可能已有其他通信。

修订 9 和 16 在初始化线程入口还会检查包头类型错误的累计次数。对于类型 `0x12`，累计达到三次可提前硬复位，合格包头会清零计数。修订 8 缺少这个入口分支。版本或驱动状态交互失败及后续初始化出错也可能引发复位。因此，正常路径能先查状态，异常路径仍可先复位。

在线程的开机采集（POV）路径中，驱动检查 22 字节状态中 `data[1]` 的最低位，并结合会话状态决定是否等待图像事件。`GetMoreOneKeyImg`（`0x17e74`）的重试路径也会复查有效位。`OnCaptureData`（`0x1dc00`）有单独的 POV 数据提交路径。有效位只能说明驱动有理由尝试处理开机采集，身份仍需由正常指纹比对确认。

## 从状态有效到递交样本

| 修订 16 的路径 | 驱动实际检查或执行的步骤 |
| --- | --- |
| `InitThread`（`0x18160`）、会话初始化（`0x24bb0`） | 原有会话在条件满足时可复用。新建会话时，驱动检查主机完成状态，再查询 MCU 的连接位。这里更新了先前查询使用的状态缓冲区。随后请求开机图像的分支读取该缓冲区的有效位。 |
| 首次请求（`0x2225c`）、接收（`0x67b2c`） | 主机清理接收槽、重置等待事件，再主动请求。接收端检查开机帧类型标记和图像校验，只将合格数据入槽并增加接收计数。图像校验失败也会触发等待事件。 |
| `gf_submit_one_key_image`（`0x70fa0`）、`OnRetryCaptureIMG`（`0x2166c`） | 主缓冲有数据、回调可用且图像基线就绪事件已触发时，驱动递交开机采集并清理主缓冲。重试槽在复制后擦除。后续身份比对仍须独立完成。 |

`GetMcuState`（`0x63a80`）用主机当前时间生成查询参数，每分钟重复。`InitThread` 保存的时长从主机发起开机帧请求前开始计算，接收索引也由主机从零累加。这些值描述主机操作，不能给出指纹实际采集时刻。已查路径尚未找到将合格帧关联到本次物理按键的字段或固件契约。

## 两个计时器从何时开始

| 三版均核实的时长 | 起点和用途 | 修订 16 的复核位置 |
| --- | --- | --- |
| 默认 2 秒 | 检查有效位和会话条件后等待图像事件。`TimeWaitForPov` 可将等待值调大。 | 默认值 `0x4e15c4` 为 2000 毫秒，初始化线程从配置偏移 `0x444` 取值。 |
| 10 秒 | 驱动已收到并接受开机数据后启动主机缓存清理计时器。 | `process_onekey_image`（`0x73a3c`）调用计时器函数（`0x706cc`）。`0x70824` 将实参设为 10，回调 `0x647d0` 调用 `ClearPOVImage`（`0x6300c`）。 |

第二项按每秒一千万个 100 纳秒单位换算为相对时间。核对依据为 [UMDF 函数表第 199 项](https://github.com/microsoft/Windows-Driver-Frameworks/blob/b6191d9543441329154da32f7ab9bdd97228dd3c/src/publicinc/wdf/umdf/2.15/wdffuncenum.h#L224)和 [WdfTimerStart](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/wdftimer/nf-wdftimer-wdftimerstart)。这两个时间都从驱动处理某个阶段开始计量。**按键至驱动接管期间 MCU 能保留多久，仍未知。**

## Linux 侧如何验证

[固定版本的 Linux 驱动](https://github.com/snikulin/libfprint-goodix-spi/tree/ddd4843bc4978c5d77f6d1ae49cce4ddad718de4) 在 `open_gpios` 请求 IRQ，在 `boot_probe` 调用 `reset_pulse`，随后才进入 `init_sequence` 做版本和状态查询。以未打补丁的驱动主文件为准，相关行分别为 356–392、655–681、755–844，复位线操作位于协议实现的 677–735 行。

一次已确认完整关机的 Linux 冷启动中，首次硬复位前的日志标记比收到状态早约 324 毫秒。此时 `pov_valid=0` 且 `available=0`，另一计数字段 `pov_count=3` 仍为正。[公开状态布局](https://github.com/lexakimov/goodix51c0_spi-reversing/blob/6fbad93d56bce76a84acd630e49eec4cabe11f50/PROTOCOL.md#L322-L377)和[独立解析器](https://github.com/lexakimov/goodix51c0_spi-reversing/blob/6fbad93d56bce76a84acd630e49eec4cabe11f50/parse_mcu_state.py#L11-L55)把这些量分开。计数为三本身不代表三帧可用。

在另一次确认完整关机的启动中，v2 实验库取得了同一 `fprintd` 进程的如下读数。该库从固定提交 `5b8e56f492e641c9faad1a716113408139c7acb8` 重建，SHA-256 为 `b3de36593b088e116dd05b2a78883a96722fe8f9b70a8fdbe2cecf991701e50e`。

| 开机后时间 | 观察结果 |
| --- | --- |
| 13.267 秒 | 首次 GPIO 硬复位前，`pov_valid=1 available=3 captures=1`。 |
| 13.594 秒 | 复位及部分常规初始化之后，`pov_valid=0 available=0 captures=0`。两次查询相隔 327.027 毫秒。 |
| 14.530 秒 | 驱动开始等待实时手指。 |
| 16.628 秒 | 检测到第二次触摸，约 212 毫秒后登录器确认认证成功。 |

两次查询之间除了硬复位，还有等待和版本通信。另一次真实触摸发生在第二个读数之后。当前证据将暂存状态消失的时段缩小到两次查询之间，仍需确认帧的内容和来源。

### v3 冷启动实测

v3 在另一轮完整关机后运行。上一启动有一条 `poweroff.target` 完成记录。安装包交付以来，可见日志中只有一次 `fprintd` 调用带 v3 标记。下表取自同一启动、同一服务调用、同一进程，按系统日志的单调时间排列。已安装的实验库与交付库摘要一致。一次性名额的回执仅管理员可读，本次核对用的是系统日志。[交付时的实验源码](https://github.com/LittleFishStars/huawei-gdix51c0-fp/tree/99598c0c2cc46e9580035dc3f29689952d0e41f9/libfprint/boot-status)

| 开机后时间 | 驱动记录 | 读数或含义 |
| --- | --- | --- |
| 14.262012 秒 | `pre=v4` | `pov_valid=1 available=3 pov_count=3 captures=2` |
| 14.300613 秒 | `version=invalid` | 版本查询失败，驱动跳过 `after-version` 复查。 |
| 14.300752 秒 | `stage=before-reset` | 驱动即将执行首次硬复位。 |
| 14.628290 秒 | `state=v4` | `pov_valid=0 available=0 pov_count=3 captures=0` |
| 15.574409 秒 | `stage=verify-wait` | 驱动开始等待实时触摸。此次调用未见 `contact` 标记。 |

从首次状态读数到版本查询失败经过 38.601 毫秒。两次状态读数相隔 366.278 毫秒，后一次位于复位标记之后 327.538 毫秒。中间经过了版本查询尝试、硬复位和部分常规初始化。缺少硬复位前的第二次读数，无法确定有效位具体在哪一步清零。两次读数的 `cleared=0 wake_fp=1 wake_ec=0` 相同。`captures` 是固件计数，值为 2 时也无法据此反推物理触摸次数。

按交付源码，驱动已发出版本请求，核对了第一份回复的外层类型和长度，并读满了随后的 6 字节。此后有三条路径会返回 `version=invalid`。可能是这 6 字节未通过确认包的内层解析或字段校验，可能是确认包通过检查后采样到中断线已拉低，也可能是后续版本回复未通过内层解析或命令、长度校验。首次读数与 `invalid` 之间没有其他驱动日志可区分这三处。[交付版版本查询实现](https://github.com/LittleFishStars/huawei-gdix51c0-fp/blob/99598c0c2cc46e9580035dc3f29689952d0e41f9/libfprint/boot-status/before-reset.h#L138-L241)

冷探测从 `pre` 到读完确认包，固定延时合计至少 33.5 毫秒。如果继续读完版本回复，固定延时至少 35.0 毫秒。实测间隔 38.601 毫秒容得下三条路径。该次调用在 `pre`、`invalid`、复位标记和后续状态四个相邻观察点之间均无额外的日志。[冷探测的读写与固定延时](before-reset.h)

常规初始化也发送 `A8` 查询。它解析外层报头、读出声明的内容，在确认包和版本回复上分别要求非空且首字节为 `B0`、`A8`，读完回复后再等待中断线拉低。冷探测另要求 6 / 26 字节、内层校验、回显与标志、版本格式，并在两包之间额外采样一次中断线。常规查询随后成功，只能说明复位后的常规条件得到满足。[常规查询入口](https://github.com/snikulin/libfprint-goodix-spi/blob/ddd4843bc4978c5d77f6d1ae49cce4ddad718de4/drivers/gdix51c0/gdix51c0.c#L763-L804) · [确认包](https://github.com/snikulin/libfprint-goodix-spi/blob/ddd4843bc4978c5d77f6d1ae49cce4ddad718de4/drivers/gdix51c0/gdix51c0-proto.c#L937-L956) · [版本回复和中断](https://github.com/snikulin/libfprint-goodix-spi/blob/ddd4843bc4978c5d77f6d1ae49cce4ddad718de4/drivers/gdix51c0/gdix51c0-proto.c#L1174-L1198)

细分诊断构建在原来的三个判断位置分别记 `ack-invalid`、`irq-low`、`reply-invalid`。两处包错误还会记录首个未通过的检查项。新读数只说明新一次启动的版本往返，前一次的 `invalid` 保留原有解释。[独立诊断包](README.md#启用一次细分诊断) · [判读检查项](README.md#解读记录)

如果复位前的复查将来能读到可用帧，下一处需验证的是它们能否保留到正常会话就绪并交给驱动。现有 Linux 实时采集入口还会记录在场手指、重拍和抬手。要验证单按登录，需要让匹配器处理来源可关联至本次启动的合格帧，并用已登记与未登记手指对照。

### 首次硬复位前读到零帧

修正版安装后，上一启动有一条 PID 1 的 `poweroff.target` 完成记录。本次开机后 12.030 秒，登录器自动发起指纹请求。系统日志中同一启动、同一 `fprintd` 服务调用和进程留下四条驱动标记。时间均从 Linux 启动起算。

| 开机后时间 | 标记 | 观察 |
| --- | --- | --- |
| 12.659465 秒 | `pre=v4` | 首次硬复位前，`pov_valid=0 available=0 pov_count=3 captures=0`。 |
| 12.660586 秒 | `stage=before-reset` | 即将执行首次硬复位。与首次读数相隔 1.121 毫秒。 |
| 13.010099 秒 | `state=v4` | 复位及部分常规初始化后，仍为 `pov_valid=0 available=0`。 |
| 13.953419 秒 | `stage=verify-wait` | 驱动开始等待实时触摸。登录器在 24.263 秒结束了这次请求，未完成登录。 |

两次状态都通过了 v4 解析，均有 `wake_fp=1`。原 v3 和细分版只有在有效位为 1、可用帧数大于零时才发出**复位前**的版本查询。本次首次读数已经使驱动跳过该查询，因此没有确认包、中断线或版本回复的检查结果。上一次在 14.262 秒还读到 3 帧，本次在 12.659 秒已读到零帧。两个时间都晚于物理按键，日志没有记录按键至取样的时长。`pov_count=3` 和唤醒标志也无法确定哪一次按键产生过图像。[状态解析](boot-status.h) · [复位前查询入口](before-reset.h)

这些结论来自普通用户可读的系统日志。安装的驱动库、选择脚本、报告和 74 配置均与修正版一致。原 v3 和细分版共享这条跳过路径，单凭这四条标记仍无法判定哪一个名额选中了该调用。管理员可用已安装的 `--selected-phases` 报告核对回执，无需再次开机。[读取回执](README.md#启用一次细分诊断) · [按启动解读记录](README.md#判读版本查询前后的状态)

### 零帧复测的依据和验证范围

这次启动没有进入复位前的版本查询，尚无机会区分确认包、中断电平和版本回复三处检查。随后一次普通重启没有新的早期驱动标记。为保留相同的诊断条件，[独立复测包](README.md#零帧后复测一次)沿用已安装的 74 细分库，不包含新的驱动库。复测若又读到零帧，仍缺少版本往返的观测点。

[安装器](trial/trial.py)按 74 的私有回执定位启动与服务调用。[日志核验](report.py)要求前一轮有唯一的 PID 1 关机完成记录，且所选 `fprintd` 进程在开机后 120 秒内依次记录首次 `0/0`、首次硬复位标记和常规初始化 `0/0`。允许随后出现等待触摸及接触标记。版本查询、重复或未知阶段、跨进程拼接、资料不全均不启用复测。

用两次实机日志和临时回执回放，只有两次读数均为 `0/0` 的序列通过，先读到 `1/3` 随后记录 `version=invalid` 的序列被排除。临时回执只测试判据，实机归属由安装时读取的原回执确认。复测有自己的 `--selected-retry` 回执。日志中的 `mrgf-fp-retry-empty environment published` 表明选择脚本已发布环境，实际读数还需核对同次调用的驱动标记。

本次通过 46 项[报告测试](test-report.py)、86 项[选择测试](trial/test-select.py)、29 项[安装和撤销测试](trial/test-manage.py)及 10 项[早期版本选择测试](once/test-select.py)。两轮隔离联测分别在复测前和名额占用后撤销。联测模拟启动、总线计数、日志和服务管理器的加载状态，实际执行三份安装包和各配置的预检查命令。`systemd-analyze verify` 通过合并配置检查。`ld.so --list` 在选中复测时解析到 74 细分库，在服务重试和后续启动时解析到常规库。原实验文件和回执均保持不变。

隔离联测未接入读头。验证单按登录还需要确认合格帧来自本次物理按键，并由现有匹配器对已登记和未登记的手指分别给出匹配与未匹配结果。

### 归档回放验证

稍后复查时，当前系统日志仅保留普通重启后的记录。Snapper 列出了清理前的只读根快照。快照清单只给出时间和属性，内容需由[安装器按编号核实](README.md#旧日志已轮转时核对只读快照)。安装时要求快照中 74 的启动标识和服务调用标识与现存私有回执逐字节一致。前次关机和本次驱动阶段必须在同一份快照中同时得到验证。

隔离测试将一条关机事件与四条驱动事件写入两份合成的二进制系统日志。真实 `journalctl` 从指定文件中查到了前一启动的关机及同次调用的零帧序列。模拟的快照只读属性为假或回执不一致时，安装器未创建复测配置。通过核验后移走模拟快照，复测仍可选择一次、回退和撤销。快照模式及默认模式均通过三包联测。新增测试后，报告、选择、管理和历史选择四组共 174 项通过。这些结果只验证归档读取和部署逻辑，实机快照里的记录仍需现场核实。

### 离线复现

在 Arch Linux x86_64、GCC 16.2.1、Meson 1.13.1 下用固定归档重建，默认库与实机已安装的 v3 逐字节一致，SHA-256 为 `dbfaf0cbcd3c57bf4124cdc3010bc2feeae42075fa306a324dad07f0e3a72809`。两个独立目录生成的细分诊断库也逐字节一致，SHA-256 为 `fd2dc74eb3bcdcb3ca70bea52a134359dbe85d84a614e77dbafcc911e9131619`。常规库、默认库和细分库的 SONAME、92 个导出符号和 13 项动态依赖相同。[构建入口](build.sh)

两种模式各通过 72 个模拟总线场景和 9 个叠加常规初始化错误的场景，每个场景都执行两次 `boot_probe`。测试核对包错误出现时每次 GPIO 读取、SPI 传输和延时的顺序，并区分内层声明长度错误和物理短读。其中一例直接使用公开记录中的 6 字节确认和 26 字节版本回复。模拟总线上的 IRQ 电平由测试设定，公开报文样例未记录它的实际变化。[模拟测试](test-version-probe.c) · [公开版本报文](https://github.com/lexakimov/goodix51c0_spi-reversing/blob/6fbad93d56bce76a84acd630e49eec4cabe11f50/PROTOCOL.md#L248-L291)

两个整库构建均通过 40 项报告测试与 19 项 Meson 测试。新旧报告读取上次实机日志时列出的五条驱动记录完全相同，新版单列了复位后的 `pov_valid=0 available=0`。上游监听器在基线和两种构建中都有同一处编译警告，提示忽略 `read` 的返回值。[报告测试](test-report.py)

首版细分部署代码通过 50 项选择测试和 20 项管理与制包测试。重复制得的安装包逐字节一致，SHA-256 为 `c4bf39a2db733f32e1bdd9aa8f04abb8cc52e104f2ec45fed1f7bf1796a10862`。在隔离挂载中执行已交付原包和此包的安装、状态和撤销命令，用模拟的启动标识与日志运行两个选择脚本。两次演练分别先撤销新包、先撤销旧包，两个回执都保留。系统自带的 `systemd-analyze verify` 解析了合并配置，动态加载器在选中实验和回退时分别解析到细分库、常规库。[选择测试](trial/test-select.py) · [管理与制包测试](trial/test-manage.py)

### 日志轮转后的关机记录

在同一启动稍后复查时，按修改时间从近到远排列，上一启动的关机记录位于第七个系统日志归档。首版细分选择器只打开活动文件和最新归档，两份文件均可读，查询却漏掉了这条记录。把本机保留的 11 份系统日志交给同一个 `journalctl` 查询后，得到唯一一条满足 PID 1、任务完成和关机目标条件的记录。

修正版在原有的一秒预检查预算内查询所有本机系统日志归档。在隔离挂载中使用同一批真实日志和相同的模拟启动条件，首版跳过，修正版选中一次；再次调用保留首份回执。此次回放检验的是关机判据。读头的具体失败项、开机帧来源和单按匹配仍待实机观察。

修正版安装包的 SHA-256 为 `aaab2e93aa329c2ae26885de147b8b9f70e7b7438e37141f866a4ead3e488897`。包中变化的文件是选择脚本和它对应的校验清单。新增回归用例覆盖了关机记录和相冲突的重启记录分散在不同归档中的情况。[选择脚本](trial/select.sh) · [回归测试](trial/test-select.py)
