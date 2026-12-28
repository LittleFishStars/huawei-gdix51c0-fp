# MateBook X Pro MRGF-XX 的 Goodix GDIX51C0 指纹驱动

Arch Linux 的系统指纹服务可通过 [libfprint 适配包](libfprint/) 使用内核自带的 `spidev` 访问读头。安装器保留发行版的 `fprintd`、系统库和 PAM 设置。

**实测通过配对、录入和比对。** 2026-12-28 在 MRGF-XX、Linux 7.3.11、`fprintd` 1.94.5 上通过 `install-local` 安装。实机芯片 ID 为 `0x2504`，系统报告 13 个录入阶段。首次配对后，独立进程关闭密钥写入也能重新连接。录入返回 `enroll-completed`，同一手指再次验证返回 `verify-match`，反向测试返回 `verify-no-match`。整机重启、睡眠唤醒和登录界面尚未实测。

**安装和首次配对分开。** 配对会改写读头内的密钥，可能需要在 Windows 中重新设置 Hello。卸载软件包也不会还原传感器里的旧密钥。仅探测芯片和查看设备列表可保留原配对。

## 在 Arch Linux 上安装

本项目已从 [华为笔记本 Linux 工具集](https://github.com/LittleFishStars/huawei-linux-tools) 拆出，保留原指纹项目的提交历史。系统指纹服务使用 [libfprint/PKGBUILD](libfprint/PKGBUILD) 构建。根目录的 [PKGBUILD](PKGBUILD) 供旧版 DKMS 调试工具使用。

首次使用请克隆独立仓库。已有源码时从仓库根目录执行 `cd libfprint`。若 `dist/` 已有本版本的安装包，可跳过 `mkdir` 和 `makepkg` 两行。

```bash
git clone https://github.com/LittleFishStars/huawei-gdix51c0-fp.git
cd huawei-gdix51c0-fp
cd libfprint
mkdir -p ../dist
PKGDEST="$PWD/../dist" makepkg -s
sudo ./install.sh install
fprintd-list "$USER"
```

安装器核对 DMI、ACPI 和 GPIO 控制器，临时绑定 `spi-GDIX51C0:00`，复位并读取芯片寄存器。读到 `0x2504` 后才执行 `pacman -U`，然后检查 `fprintd` 在 D-Bus 上返回的读头名称和录入阶段数。若服务检查失败，脚本会尝试卸载刚安装的包并释放绑定。首次使用时，`fprintd-list` 返回读头名称和 `has no fingers enrolled` 表示已发现读头，当前账户还没有指纹模板。

- `sudo ./install.sh probe` 只测芯片通信。脚本仅释放本次建立的临时绑定。
- `sudo ./install.sh trial` 在安装前用 `/run` 下的临时配置测试系统服务，退出时清理配置和临时绑定。测试时请结束其他指纹操作。
- 若 `pacman` 正忙且依赖已齐，可用 `sudo ./install.sh install-local` 独立安装到 `/opt/huawei-mrgf-fprint`。此模式将服务配置和设备规则链接到 `/etc`，不登记到软件包数据库。两种安装方式请二选一。切换前先卸载当前版本，保留其他软件的数据库锁。
- 两种方式都用 `sudo ./install.sh remove` 卸载，保留指纹模板与配对文件。独立安装会先校验文件，遇到被修改的文件会停止。
- 若设备已由旧 DKMS 驱动占用，先卸载旧包并重启，确保两套方案不会同时接管读头。

## 首次配对与录入

配对工具依赖 `python-gobject`。手指离开读头，在 `libfprint/` 下操作。

- 已有配对时执行 `sudo ./pair.sh --check`，只验证已有配对。若配对中断后本机已有配对文件，也先用此命令检查，保留原文件。
- 首次配对时，确认接受对 Windows Hello 的影响后才运行 `sudo ./pair.sh --replace-sensor-pairing`。脚本遇到既有配对文件会停止。写入后会用独立进程验证配对。系统服务默认关闭自动配对。

用当前桌面账户运行 [录入工具](libfprint/enroll.sh)，按实际手指指定标签。右手拇指用 `right-thumb`，右手食指用 `right-index-finger`。账户没有模板时工具会录入并验证，已有指定手指时只验证，只有其他模板时会停止。安装 `libnotify` 后，还会显示桌面进度提示。

```bash
./enroll.sh right-thumb
```

若出现系统认证框，先在本机完成认证。用指腹覆盖电源键上的指纹区，轻触约一秒后完全抬起，稍换角度再触摸。无需按下电源键。若连续 60 秒没有检测到手指，本轮录入会超时。看到 `enroll-completed` 后再轻触一次验证。之后也可以单独运行 `fprintd-verify -f right-thumb`，或用 `fprintd-list "$USER"` 确认系统中的手指标签。这些操作不会启用 PAM 指纹登录。

## 打包与验证范围

源码固定在 [libfprint v1.94.100](https://gitlab.freedesktop.org/libfprint/libfprint/-/tree/80a4b5ec612892c5c056c48dddaa561452cf37ec) 和 [MRGF-XX 社区分支](https://github.com/snikulin/libfprint-goodix-spi/blob/ddd4843bc4978c5d77f6d1ae49cce4ddad718de4/docs/MRGF-XX.md)。[PKGBUILD](libfprint/PKGBUILD) 校验两份源码，使用新版 Meson 驱动表。本版本通过了 14 项 Goodix、3 项 libfprint 核心和 2 项元数据测试。`fprintd` 通过独立的 systemd 配置加载驱动，包管理模式使用 `/usr/lib/huawei-mrgf-fprint`，独立安装使用 `/opt/huawei-mrgf-fprint`。系统更新后可重跑 `probe`、`fprintd-list` 和 `fprintd-verify` 验证兼容性。

本机 ACPI 同时给出 HID 和 CID，实际别名是 `acpi:GDIX51C0:GDIX51C0:`。[udev 规则](libfprint/71-huawei-mrgf-fprint.rules) 匹配重复标识和机型，并跳过已绑定的设备。芯片探测在读取 OTP、配对、采图之前结束。芯片 ID 和设备列表只能证明通讯与枚举，指纹匹配要通过实指录入和验证来确认。

## 旧版 DKMS 调试工具

下文记录独立内核模块和 Python 调试工具的开发过程。它们与上面的系统服务方案互斥，适用于底层实验。

- 内核模块 `gdix51c0_fp.ko` 只做三件事：绑定 ACPI 设备、把全双工 SPI 搬运
  暴露成 `/dev/gdix51c0`、把中断计数暴露成 ioctl
- 线协议、TLS-PSK 加密、white-box 密钥封装、RAW12 图像解码全在 Python 里
- 传感器在 TLS 之上传图像，所以必须先把 PSK 部署进去才能采图；这一步是
  **破坏性** 的，会覆盖 Windows 侧正在用的密钥

旧版已通过模块编译和协议离线自检，未验证真机采图。

## 硬件事实

| 项目 | 值 |
| --- | --- |
| ACPI HID | `GDIX51C0`（`acpi:GDIX51C0:GDIX51C0:`） |
| ACPI 路径 | `\_SB_.PC00.SPI0.SPBA` |
| SPI 设备 | `spi-GDIX51C0:00`，父控制器 `pxa2xx-spi.6`（PCI 8086:51aa） |
| 芯片 ID | `0x2504`（sensor type 12，算法 ChicagoHS） |
| 传感器阵列 | 64（快轴）× 80（慢轴），5120 像素，12 bit 打包成 7680 字节 |
| SPI 模式 | mode 0，8 bit，10 MHz，单次最多 2048 字节 |
| 加密 | TLS 1.2，cipher `PSK-AES128-GCM-SHA256`，PSK identity `Client_identity` |
| 密钥封装 | 102 字节 white-box 容器，写入寄存器 `0xbb010003` |

## 仓库目录

```
libfprint/   系统 fprintd 适配包、芯片探测、安装、配对与录入工具
driver/      gdix51c0_fp.c + Makefile   内核传输模块（开发用）
tools/       gdix51c0/                  用户态协议栈（Python）
  transport.py   /dev/gdix51c0 的 ioctl 封装
  wire.py        Goodix 线协议组帧/解帧
  proto.py       包级收发与四种命令时序
  config.py      0x90 配置块（232 字节，含 DAC 与时序）
  psk.py         102 字节 white-box 密钥容器
  tls.py         TLS 1.2 PSK 通道（MemoryBIO + 补丁）
  image.py       RAW12 解码与 PGM/ASCII 输出
  session.py     初始化序列、采图、FDT
packaging/   dkms.conf.in / Makefile.kbuild / .install / 启动器
PKGBUILD     旧版 DKMS 调试工具的包定义
tests/       假设备驱动的协议时序单测（不需硬件）
docs/        逆向报告
analysis/    ACPI 与协议取证材料
```

### 安装旧版工具

```bash
makepkg -si
```

包做两件事：

1. 把内核模块源码装到 `/usr/src/gdix51c0-fp-0.1.14/`，触发 DKMS 为每个已装
   内核编译（pacman 的 dkms hook 自动执行）
2. 把 `gdix51c0` 工具装到 `/usr/bin`，Python 包装进 site-packages

依赖 `dkms`、`python`、`python-cryptography`；`python-pillow` 可选（导出 PNG）。

### 调试旧版工具

```bash
sudo modprobe gdix51c0_fp     # 绑定 spi-GDIX51C0:00，创建 /dev/gdix51c0
sudo gdix51c0 info            # 设备/中断/速率概览

sudo gdix51c0 diag            # 裸总线诊断：MISO 原始字节 + 中断速率
sudo gdix51c0 pin             # 试 GpioIo 的真实用途（复位/使能/片选）
sudo gdix51c0 otp             # 芯片 ID、OTP、自校准 DAC
sudo gdix51c0 capture --wait -o ~/finger.pgm
sudo gdix51c0 capture --ascii # 终端直接看纹路
gdix51c0 selftest             # 不需要硬件的纯软件自检
python3 /usr/share/doc/gdix51c0-fp/tests/test_proto.py   # 协议时序单测（假设备）
```

模块参数（`/etc/modprobe.d/` 里调）：

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `reset_gpio_index` | 1 | `_CRS` 里 GPIO 资源的**全局**序号（GpioIo 与 GpioInt 数在一起）——复位脚 |
| `reset_active_low` | -1 | 复位脚极性：-1=跟随 `_CRS`，0=高有效，1=低有效 |
| `irq_resource_index` | 0 | `_CRS` 里第几个 GpioInt 是中断 |
| `irq_gpio_index` | -1 | 额外把某个 GpioIo 当可读电平的中断脚（同样是全局序号） |
| `irq_edge_trigger` | 1 | 中断用**双边沿**触发（与官方驱动一致）。本机 `_CRS` 把 GpioInt 写成 level，按 level 配会在线上持续 active 时无限重触发（实测约 1200 次/秒）；设 0 可退回跟随 `_CRS` |
| `speed_hz` | 10000000 | SPI 时钟 |
| `chunk_bytes` | 2048 | 单次 `spi_transfer` 上限 |

### 旧版协议与 GPIO

**1. 头和载荷要分两个 CS 周期发。** 官方驱动的调用序列是 `write(hdr, 4)` 然后
`write(payload, len)`，不是一个连续缓冲。合并发送时 MCU 会在两段之间丢字节。

**2. 采图前有 80 ms 必须完全静默。** 读阵列大约 73 ms，这期间 SPI 上不能有
任何时钟。上游如果用异步线程轮询中断，会把模拟读出在固定行截断（社区称之为
"row-31 cliff"，错误码 `0x0b78`）。本实现没有后台线程，静默窗口天然成立。

**3. TLS 记录走 `0xb0` 外框，普通命令走 `0xa0`。** 外框只表示搬运类别，包的
语义看载荷首字节。图像是 `0x17`（TLS 应用数据），不是命令号。

**4. 本机有两路 GPIO。** 使用 ACPI 映射表后，旧模块能从 `_CRS` 取得中断脚 321 和复位脚 140。调试时可读取模块导出的资源表。

```bash
cat /sys/bus/spi/devices/spi-GDIX51C0:00/resources
```

### 旧版模块的现场记录

已确认（2026-10-18，root 权限下用 libgpiod 实测）：

- 旧版 SPI 控制器记录到传输（`errors=0`、`bytes_tx == bytes_rx`），当时缺少有效的芯片回复
- 复位脚 `gpio-140`、中断脚 `gpio-321` 均由 ACPI `_CRS` 正确解析并接管
- ACPI `_INI` 里有两次 `SHPO`（直接写 GPIO 寄存器置输出高），是 BIOS 的上电序列

当时观察到以下现象，后续 `spidev` 实测已取得有效回复。具体时序差异尚未逐项分离。

- INT 引脚（321）持续以约 **1.2 kHz** 输出方波（上升沿/下降沿数量相当），
  内部上拉/下拉都无法改变，且**与驱动是否加载无关**
- MISO 恒为 `0xff`，SPI 控制器却报告每次传输都成功

在同样的连接下，这台机器原生安装 Windows 时指纹可正常用于登录与密码验证，
说明硬件本身完好。详见 [`analysis/live_measurements.md`](analysis/live_measurements.md)
与 [`analysis/spba_acpi.asl`](analysis/spba_acpi.asl)。

## 旧版调试工具与上游的关系

协议细节参考了 [libfprint-goodix-spi](https://github.com/berkekbgz/libfprint-goodix-spi)
（LGPL-2.1-or-later）与社区对 `gfspi.dll` 的逆向结论。本项目的差异：

- 上游用 spidev + 用户态 SPI，本项目用真内核模块（能拿 GPIO、保证 CS 时序）
- 上游给 libfprint 打补丁做影子库，本项目先做独立的 `gdix51c0` 工具
- 上游靠 listener 线程 + suppress 标志处理静默窗口，本项目改为同步调用

## 许可证

旧版工具及安装脚本使用 GPL-2.0-or-later。独立库、对应上游补丁及芯片探测程序使用 LGPL-2.1-or-later。安装包内附两个上游项目的许可文本。
