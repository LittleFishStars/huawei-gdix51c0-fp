# 观察 MateBook X Pro MRGF-XX 冷启动时的指纹读头状态

这个实验检查首次 GPIO 硬复位前后，指纹读头报告的开机采集（POV）有效位和可用帧数有无变化。动机和证据见[原厂驱动的电源回调分析](report.md)。

**复位前查询仅经过离线模拟，尚未在冷启动时验证。** 诊断默认关闭。驱动始终执行原有硬复位和正常指纹比对。诊断代码不请求图像、不记录原始报文或模板，也不向登录流程返回判断结果。

## 构建和检查

在 Arch Linux x86_64 上按 [PKGBUILD](../PKGBUILD) 准备构建和测试依赖，另需 Git、curl、GNU patch、GCC 及其 ASan 和 UBSan 运行库。用普通用户从仓库根目录运行，输出目录须尚未创建。

```bash
work=$(mktemp -d)
bash libfprint/boot-status/build.sh "$work/build"
```

[构建脚本](build.sh) 校验两份固定版本的源码，应用项目补丁和[观察补丁](observe.patch)，在 `$work/build` 下生成 `libfprint-2.so.2`。脚本不安装库或访问读头。离线重建可将 `FP_ARCHIVES` 设为存放上次构建的 `exact.tar.gz` 和 `source.tar.gz` 的目录绝对路径。

构建会运行[状态解析和重试测试](test-boot-status.c)、[模拟总线测试](test-before-reset.c)、[模拟日志测试](test-report.py)及 Meson 的 `unit-tests`、`data` 套件。C 测试使用 ASan 和 UBSan。模拟总线用 GNU 链接器替换时钟、机型读取、GPIO 和 SPI 操作。日志测试只需 Python 3.10 及以上版本，可以单独运行。

```bash
python3 -I -S -B libfprint/boot-status/test-report.py
```

## 两种观察方式

| 首次启动的 `fprintd` 进程环境 | 诊断产生的额外设备通信 |
| --- | --- |
| 未设置 `MRGF_BOOT_STATUS=1` | 无，诊断关闭。 |
| 仅设置 `MRGF_BOOT_STATUS=1` | 无，记录正常流程在硬复位后、传感器软件复位前收到的状态，兼容 v1。 |
| 同时设置 `MRGF_BOOT_STATUS=1` 和 `MRGF_BOOT_BEFORE_RESET=1` | 符合条件时，硬复位前额外发送一次 NOP 前缀和一次 MCU 状态请求。 |

[复位前查询](before-reset.h)只在本进程第一次进入 `boot_probe` 时考虑执行，要求 DMI 产品名为 `MRGF-XX`、开机未满 90 秒且已有可用的 SPI 和 IRQ 句柄。开始时和每次写入前均检查 IRQ。等待应答时仅轮询 IRQ 电平。IRQ 拉高后先读 4 字节外头，只有类型 `0xa0`、校验正确且长度恰好为 26 时，才再读 26 字节。两次观测共用[状态解析器](boot-status.h)，核验命令、长度、校验和、版本和芯片标识。诊断没有重试，200 毫秒的软件预算包含等待和传输间隔，内核调用阻塞时实际耗时可能更长。

额外查询本身可能影响读头状态。进程内的一次性限制在服务重启后会重新开始。实机对照还需要外部启动配置。旧版实验库只记录复位后事件。

## 已有 v1 诊断的最后一次机会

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

`skipped` 表示前置条件未满足，`busy` 表示请求尚未发完时 IRQ 已经拉高，`io` 表示输入输出失败或短传输，`timeout` 表示软件预算耗尽，`header` 表示外头不符。`invalid` 表示内层报文检查失败，`unsupported` 表示版本或芯片不适用，`interrupted` 表示首次状态返回前又发生了复位。以上情况均按未知处理。

报告只比较同一启动、相同进程且服务调用标识一致的唯一一组有序记录。先看 `pre`，再看 `before-reset`，最后看 `state`。缺失、重复和乱序都会使对照结果未知。`pov_valid=1->0` 表示有效位在这段时间消失，中间还有状态查询、硬复位、等待和版本交互。`0->0` 只说明两个观察点都没有看到有效位。任何读数组合都不证明身份或样本新鲜度。

实现依据见[固定版本的驱动](https://github.com/snikulin/libfprint-goodix-spi/tree/ddd4843bc4978c5d77f6d1ae49cce4ddad718de4)、[同款读头的状态布局](https://github.com/lexakimov/goodix51c0_spi-reversing/blob/6fbad93d56bce76a84acd630e49eec4cabe11f50/PROTOCOL.md#L333-L377)和[公开解析器](https://github.com/lexakimov/goodix51c0_spi-reversing/blob/6fbad93d56bce76a84acd630e49eec4cabe11f50/parse_mcu_state.py)。
