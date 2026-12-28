# 观察 MateBook X Pro MRGF-XX 冷启动时的指纹读头状态

这个实验检查驱动首次初始化时，读头是否仍报告开机采集（POV）有效。补丁只解析驱动已经收到的 MCU 状态，保留原有复位、采集、指纹比对和登录流程。诊断代码不发送额外设备命令，不记录原始报文、指纹图像或模板。

**观察点位于 GPIO 硬复位之后、传感器软件复位之前。** 即使此时有效位为零，复位前也可能有过采集。即使有效位为一，样本来自哪次启动、按键者的身份和指纹匹配结果仍需独立验证。

## 构建和检查

在 Arch Linux x86_64 上按 [PKGBUILD](../PKGBUILD) 准备构建和测试依赖，另需 Git、curl、GNU patch、GCC 及其 ASan 和 UBSan 运行库。用普通用户从仓库根目录运行，输出目录须尚未创建。

```bash
work=$(mktemp -d)
bash libfprint/boot-status/build.sh "$work/build"
```

[构建脚本](build.sh) 校验两份固定版本的源码，应用项目补丁和 [观察补丁](observe.patch)，再运行合成报文和重试测试，以及 Meson 的 `unit-tests`、`data` 测试。它在 `$work/build` 下生成 `libfprint-2.so.2`，不会安装到系统或访问读头。离线重建可将 `FP_ARCHIVES` 设为存放上次构建的 `exact.tar.gz` 和 `source.tar.gz` 的目录绝对路径。

## 做一次冷启动对照

诊断默认关闭。实验环境需单独为首次启动的 `fprintd` 进程加载这份库，并设置 `MRGF_BOOT_STATUS=1`。本目录不部署服务配置。每个进程只观察首次激活，测试前保留原有密码登录方式。

1. 完全关机，等电源指示灯熄灭。用已登记的手指正常按一下电源键，随即松开。
2. 不再接触读头或键盘。登录界面出现后等到自动验证结束，若仍停留在登录界面，用密码进入系统。
3. 先查看本次记录。再用未登记的手指重复相同步骤，比较两次首次状态和实时接触事件。

在有权读取系统日志的账户中运行[报告工具](report.py)。第一条查看当前启动，第二条查看上次启动。

```bash
python3 -I -S -B libfprint/boot-status/report.py
python3 -I -S -B libfprint/boot-status/report.py --boot -1
```

## 解读记录

报告显示上一次 systemd 退出请求和本次启动前 120 秒内可见的事件。`poweroff requested` 表示系统收到关机请求，仍需本人确认机器已关机。`reboot requested` 对应重启。若有 Noctalia 的启动记录，`conversation-accepted` 仅说明登录器接受了这次认证。

| 事件 | 含义 |
| --- | --- |
| `stage=before-reset` | 驱动即将开始首次硬复位，此处还没读取状态。 |
| `state=v4` | 收到了长度、校验和、版本与芯片型号均符合预期的状态。 |
| `stage=verify-wait` | 验证流程进入等待实时触摸的阶段。 |
| `stage=contact` | 驱动检测到接触，尚未报告匹配结果。 |

`pov_valid` 是开机采集有效标志，`available` 是可用帧计数。`pov_count` 是独立的 POV 计数字段，在可用帧为零时也可能为正。`captures` 和 `cleared` 分别是开机采集和清除计数，`wake_fp` 和 `wake_ec` 是唤醒来源标志。这些字段仅用于比较启动行为。

`invalid` 表示报文检查失败，`unsupported` 表示版本或芯片不适用，`interrupted` 表示首次状态返回前又发生了复位。遇到这些情况或缺少状态记录时，结果均为未知。

实现依据见[固定版本的驱动](https://github.com/snikulin/libfprint-goodix-spi/tree/ddd4843bc4978c5d77f6d1ae49cce4ddad718de4)、[同款读头的状态布局](https://github.com/lexakimov/goodix51c0_spi-reversing/blob/6fbad93d56bce76a84acd630e49eec4cabe11f50/PROTOCOL.md#L333-L377)和[公开解析器](https://github.com/lexakimov/goodix51c0_spi-reversing/blob/6fbad93d56bce76a84acd630e49eec4cabe11f50/parse_mcu_state.py)。
