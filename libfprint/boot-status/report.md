# MateBook X Pro MRGF-XX 的开机指纹如何交给驱动

**最值得验证的差异是首次硬复位的时机。** 与本机硬件 ID 匹配的 Windows 驱动有一条正常启动路径，先向读头的微控制器（MCU）查询状态，再决定是否等待开机采集数据。当前 Linux 驱动在第一次查询前先复位 MCU。目前仍缺同一次冷启动的复位前读数，尚不清楚按键时是否已有有效采集，也不清楚复位是否使其失效。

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

## 两个计时器从何时开始

| 三版均核实的时长 | 起点和用途 | 修订 16 的复核位置 |
| --- | --- | --- |
| 默认 2 秒 | 检查有效位和会话条件后等待图像事件。`TimeWaitForPov` 可将等待值调大。 | 默认值 `0x4e15c4` 为 2000 毫秒，初始化线程从配置偏移 `0x444` 取值。 |
| 10 秒 | 驱动已收到并接受开机数据后启动主机缓存清理计时器。 | `process_onekey_image`（`0x73a3c`）调用计时器函数（`0x706cc`）。`0x70824` 将实参设为 10，回调 `0x647d0` 调用 `ClearPOVImage`（`0x6300c`）。 |

第二项按每秒一千万个 100 纳秒单位换算为相对时间。核对依据为 [UMDF 函数表第 199 项](https://github.com/microsoft/Windows-Driver-Frameworks/blob/b6191d9543441329154da32f7ab9bdd97228dd3c/src/publicinc/wdf/umdf/2.15/wdffuncenum.h#L224)和 [WdfTimerStart](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/wdftimer/nf-wdftimer-wdftimerstart)。这两个时间都从驱动处理某个阶段开始计量。**按键至驱动接管期间 MCU 能保留多久，仍未知。**

## Linux 侧如何验证

[固定版本的 Linux 驱动](https://github.com/snikulin/libfprint-goodix-spi/tree/ddd4843bc4978c5d77f6d1ae49cce4ddad718de4) 在 `open_gpios` 请求 IRQ，在 `boot_probe` 调用 `reset_pulse`，随后才进入 `init_sequence` 做版本和状态查询。以未打补丁的驱动主文件为准，相关行分别为 356–392、655–681、755–844，复位线操作位于协议实现的 677–735 行。

一次已确认完整关机的 Linux 冷启动中，首次硬复位前的日志标记比收到状态早约 324 毫秒。此时 `pov_valid=0` 且 `available=0`，另一计数字段 `pov_count=3` 仍为正。[公开状态布局](https://github.com/lexakimov/goodix51c0_spi-reversing/blob/6fbad93d56bce76a84acd630e49eec4cabe11f50/PROTOCOL.md#L322-L377)和[独立解析器](https://github.com/lexakimov/goodix51c0_spi-reversing/blob/6fbad93d56bce76a84acd630e49eec4cabe11f50/parse_mcu_state.py#L11-L55)把这些量分开。计数为三本身不代表三帧可用。

[对照实验](README.md)只在显式启用时额外询问一次状态。它省略原厂快速检查中的版本和驱动状态交互，以减少干预。有些固件可能要先完成这些步骤才应答。中断线忙、丢包、超时和缺少读数均属于未知。若复位前有效、复位后无效，就能把变化定位到两个观察点之间。要归因于复位本身，还需排除查询副作用、时间流逝及其他初始化操作。

离线检查覆盖合成报文、模拟总线、旧日志兼容和有序配对。基线及实验库均通过 19 项 Meson 测试，导出符号列表一致。两者编译时均提示上游监听器第 421 行忽略一次 `read` 的返回值。上述验证没有测试真实冷启动的通信时序、样本来源、指纹匹配或登录成功率。
