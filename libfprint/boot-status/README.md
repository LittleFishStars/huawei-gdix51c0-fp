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

额外查询本身可能影响读头状态。进程内的一次性限制在服务重启后会重新开始。若安排实机对照，应由外部启动配置限定为新启动、总线此前无传输、只加载一次实验库，并保留原有密码入口及回退方式。本目录没有部署此配置。旧版实验库只记录复位后事件。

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
