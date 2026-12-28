# Noctalia Greeter 的首次指纹提示

[补丁](startup.patch) 适用于 [Noctalia Greeter 1.7.3](https://github.com/noctalia-dev/noctalia-greeter/tree/v1.7.3)。登录界面首次显示后等待 750 毫秒，再为指定的普通账户发起一次现有的认证流程。看到提示后轻触读头即可，省去空着密码框按回车的步骤。

**启用前先验证原有登录方式。** 空着密码框按回车应触发指纹验证，未匹配或超时后应留在登录界面，密码登录也应正常。部分 PAM 配置会把空提交计为一次失败，启用前请核对本机的失败锁定策略。在密码为空或允许空口令通过的系统上请保留原版。

## 在 Arch Linux 上构建并测试

准备 Git、Python 3、Meson、Ninja、GCC、binutils 和 [Noctalia Greeter](https://github.com/noctalia-dev/noctalia-greeter/blob/v1.7.3/meson.build) 的构建依赖，包括 `stb`、`nlohmann-json`、`tomlplusplus`、`wayland-protocols` 和 `wlroots0.20`。图形测试需要支持 Wayland 的 EGL 和 Mesa 软件渲染。以 UID 不低于 1000 的本地普通用户从本仓库根目录运行。

```bash
work=$(mktemp -d)
cp -a integrations/noctalia/. "$work/"
(cd "$work" && bash ./rebuild.sh)
```

[重建脚本](rebuild.sh) 校验源码提交和归档摘要，应用补丁并运行上游测试与 21 个隔离场景。输出位于 `$work/build/release-greeter`。脚本保留构建目录供检查，系统登录器和 PAM 设置保持原样。

[集成测试](check-flow.py) 在虚拟显示上运行真实客户端和合成器，由模拟 greetd 检查请求的内容、顺序和次数。键盘用例使用[独立测试程序](input-test.cpp)输入合成文本。测试只核对会话启动请求，未启动真实桌面或调用指纹设备。

## 接入已有登录环境

- 使用现有的 Noctalia 会话启动器。通过 `NOCTALIA_GREETER_BIN` 指向独立安装、由管理员拥有的客户端。在登录器自己的环境中设置 `NOCTALIA_GREETER_FINGERPRINT_USER`，值为允许主动提示的账户名。保留原版作为回退入口。
- 只有当前账户与指定账户一致、已选中有效的 Wayland 会话，且 `[auth]` 中已有 `allow_empty_password = true` 时，客户端才会发起请求。认证是否成功始终由 greetd 和 PAM 决定。
- 每个客户端进程最多自动尝试一次，多个屏幕共享该次数。若需要限制为每次开机一次，由本机启动器记录本次启动是否已尝试。再次进入登录界面时使用原版。启动标记只用于抑制重复提示。
- 首次提示前按键或点击会跳过自动验证。等待指纹时开始输入密码会请求取消指纹验证。只有用户主动提交、且旧会话确认已取消后，密码才会进入新会话。PAM 串行处理，切换可能要等待读头超时。按 Esc 可撤销等待中的提交。
- 回退时恢复原会话启动命令并去掉上述两个环境变量。发行版登录器、会话或认证配置更新后，先用原版验证登录流程，再评估补丁兼容性。

## 真机验收

用已录入的手指在登录提示出现后轻触读头，确认无需回车即可进入指定桌面。再分别检查未登记手指、无触摸超时和密码登录。真实硬件结果需独立验收。

此补丁只触发实时验证。关机时按一次电源键后立即松手，涉及固件保存和传递本次按压的能力。[上游预热功能](https://github.com/berkekbgz/libfprint-goodix-spi/pull/3)只准备设备，实际采集和比对从认证请求开始。

上游代码及补丁中引用的片段遵循 [Noctalia Greeter 的 MIT 许可证](LICENSE)。
