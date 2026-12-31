# MateBook X Pro MRGF-XX 的开机指纹如何交给驱动

**在同一次完整关机后的启动中，本机读头在 Linux 首次硬复位前报告开机采集有效、可用帧数为 3。** 327 毫秒后，常规初始化读到的有效位和可用帧数都已清零。与本机硬件 ID 匹配的 Windows 驱动在正常路径上先查询状态，待设备与会话就绪后主动请求开机帧。Linux 目前使用随后触摸产生的新样本完成身份比对。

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

新版在首次硬复位前单独加入一次固件版本查询，并在同一 IRQ 周期核验版本命令的确认和应答，随后复查状态。这样可以检验可用状态能否跨过一项正常初始化通信。如果复查仍有可用帧，下一步才是验证这些帧能否保留到正常会话就绪，并由专用接收路径取得。Linux 的实时采图入口还会记录在场手指并处理重拍和抬手，将暂存样本交给比对时必须保留这一区别。[实验条件和判据](README.md#判读版本查询前后的状态)

本次在 Arch Linux x86_64、GCC 16.2.1、Meson 1.13.1 下用固定归档重建。v3 库的 SHA-256 为 `dbfaf0cbcd3c57bf4124cdc3010bc2feeae42075fa306a324dad07f0e3a72809`。v2、v3 两版的 92 个导出符号和 13 项动态依赖逐项一致。53 个模拟总线场景均执行两次实际的 `boot_probe` 函数，覆盖复查、重复调用、提前清理复位、取消和传输错误。14 项日志测试、10 项原启动选择器测试和 19 项 Meson 测试全部通过。上游监听器第 421 行在新旧两次构建中都提示忽略了一次 `read` 的返回值。v3 的冷启动通信时序、样本来源和单次按键的身份比对仍待实机验证。
