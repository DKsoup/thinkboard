# ThinkBoard

[English](README.md) · **简体中文**

**让你的 ThinkPad 重获新生。**

ThinkBoard 把 **ThinkPad X230** 变成 Mac 的蓝牙键盘和鼠标。用你熟悉的 ThinkPad 键盘打字，推动小红点移动指针，按住中键就能滚动。单按 <kbd>ThinkVantage</kbd>，键盘和小红点就能切回 X230 本机。

X230 通过内置蓝牙发送标准 BLE HID 报告。Mac 直接在系统蓝牙设置里配对，无需额外安装驱动或接收程序。

**1.0.0-rc.2** · Arch Linux x86_64 · 单一接收端 · [MIT + NO CLAUDE](LICENSE)

[快速安装](#快速安装) · [首次配对](#首次配对) · [日常操作](#日常操作) · [专用模式](#专用模式) · [故障排查](#故障排查) · [卸载](#卸载)

> [!IMPORTANT]
> [ThinkBoard v1.0.0-rc.2](https://github.com/DKsoup/thinkboard/releases/tag/v1.0.0-rc.2) 已作为 GitHub 预发布版提供，尚未发布到 npm。请先在备用 X230 上验证。由 ThinkBoard CLI 管理的 RC.1 可按[更新](#更新)步骤升级。遇到更早的旧服务，请保留原配置，仅运行 `thinkboard status` 和 `thinkboard doctor`。

## 快速安装

以下命令都在 **X230** 上执行。Mac 只参与后面的蓝牙配对。

**中文显示（Beta）默认关闭。** 即使系统语言是中文，CLI、状态屏和桌面通知也默认显示英文，状态屏不会改动控制台字体。只想试用一次中文提示，可执行 `THINKBOARD_ZH_BETA=1 THINKBOARD_LANG=zh thinkboard --help`。

只有设为 `THINKBOARD_ZH_BETA=1` 才会开启语言检测。各进程启动时依次读取 `THINKBOARD_LANG`、`LC_ALL`、`LC_MESSAGES`、`LANGUAGE`（第一项）和 `LANG`。中文环境显示简体中文，其他环境显示英文。单次命令不会改变服务设置。sudo 等系统工具沿用自身语言设置。

### 1. 准备环境

| 项目 | 要求 |
| --- | --- |
| 电脑 | ThinkPad X230，内置键盘、小红点和 ThinkVantage 键均可用 |
| 系统 | Arch Linux x86_64，普通用户已登录，有可用的 systemd 用户会话和 sudo 权限 |
| 蓝牙 | BlueZ 已运行，适配器已开启，支持低功耗蓝牙广播和 GATT 服务端 |
| 软件 | Node.js 22+、npm、Python 3.10+、PyGObject 和 curses |

如果缺少依赖，可在 Arch Linux 上安装。安装系统软件包需要可用的软件源。

```sh
sudo pacman -S --needed git nodejs npm python python-gobject bluez bluez-utils
```

### 2. 安装命令行工具

将[离线安装包](https://github.com/DKsoup/thinkboard/releases/download/v1.0.0-rc.2/thinkboard-1.0.0-rc.2.tgz)和 [SHA-256 校验文件](https://github.com/DKsoup/thinkboard/releases/download/v1.0.0-rc.2/thinkboard-1.0.0-rc.2.tgz.sha256) 下载到同一目录，进入该目录后跳过构建步骤。若要从同一版本的源码构建，请执行以下命令。

```sh
git clone --branch v1.0.0-rc.2 --depth 1 https://github.com/DKsoup/thinkboard.git
cd thinkboard
npm ci --offline --ignore-scripts --no-audit --no-fund
npm run bundle
cd dist
```

在安装包目录中执行 `sha256sum -c thinkboard-1.0.0-rc.2.tgz.sha256`，确认结果为 `OK` 后再安装。

用普通账户安装。下面的 npm 命令从本地文件读取安装包，只安装命令行工具，不会启动键鼠服务。

```sh
export PATH="$HOME/.local/bin:$PATH"
npm install --global --prefix "$HOME/.local" --offline --ignore-scripts --no-audit --no-fund ./thinkboard-1.0.0-rc.2.tgz
thinkboard --version
thinkboard doctor
```

版本应显示 `1.0.0-rc.2`。`doctor` 会检查蓝牙、输入设备、系统依赖和旧版配置。如果新终端找不到命令，可直接使用 `"$HOME/.local/bin/thinkboard"`，或把上面的 `export PATH` 加入自己的 shell 配置。

### 3. 预览并启用服务

默认配置保留 X230 的桌面、音频和睡眠策略。首次配置前，先确认是否需要以下选项。

- **已经与 Mac 绑定**的用户可用 `bluetoothctl devices Paired` 查看地址，给下面两条 `setup` 命令都加上 `--host` 和 Mac 的蓝牙地址。完成后可直接单按模式键连接，跳过首次配对。
- **准备长期用作专用键鼠**的用户请先阅读[专用模式](#专用模式)，在首次配置时选好参数。

```sh
thinkboard setup --dry-run
```

> [!WARNING]
> 正式执行 `setup` 时，工具会请求 sudo 授权，通过 udev 将内置键盘、小红点和 ThinkVantage 三个设备节点交给当前账户。这意味着该账户的进程可以读取这些设备的输入，包括其他本机会话中的输入。请只在可信的单用户机器上使用，并准备好备用键盘或 SSH 连接。

确认预览内容后执行以下命令。不要给整个 CLI 加 `sudo`。

```sh
thinkboard setup
thinkboard status
```

首次启动应看到服务为 `active`，模式为 `normal`。此时键盘和小红点仍控制 X230。

## 首次配对

1. **在 Mac 上**打开「系统设置 → 蓝牙」，停留在设备列表。
2. **在 X230 上**双击 <kbd>ThinkVantage</kbd>。蓝牙配对代理就绪后，程序开始广播并开启最长 120 秒的配对窗口。如果代理注册失败，程序会取消配对，保留原来可用的连接或回到普通模式。
3. **在 Mac 上**选择 **ThinkPad X230** 并连接。配对采用 Just Works，请在可信环境中操作，避免附近其他设备抢先请求配对。
4. 配对成功后会进入蓝牙模式。等键盘和鼠标都连接就绪，在 Mac 的空白文档中试打一行文字，再推动小红点。
5. 单按 <kbd>ThinkVantage</kbd> 切回 X230。下次使用同一台 Mac 时，单按即可再次进入蓝牙模式。

## 日常操作

| 在 X230 上的操作 | 结果 |
| --- | --- |
| 单按 <kbd>ThinkVantage</kbd> | 在本机和蓝牙键鼠模式之间切换 |
| 双击 <kbd>ThinkVantage</kbd> | 打开配对窗口 |
| 配对期间单按 <kbd>ThinkVantage</kbd> | 提前结束配对窗口，进入蓝牙模式 |
| 推动小红点 | 移动指针 |
| 按住中键，上下或左右推动小红点 | 纵向或横向滚动 |
| <kbd>Ctrl</kbd> / <kbd>Alt</kbd> / <kbd>Windows</kbd> | 分别对应 Mac 的 <kbd>Control</kbd> / <kbd>⌘ Command</kbd> / <kbd>⌥ Option</kbd> |

**连接中断时**，程序会释放本机输入。进入蓝牙模式后，如果约 20 秒仍未找到可接收键鼠报告的主机，程序会退回普通模式。这个计时与 120 秒的配对窗口相互独立。

**同一适配器连接了多台设备时**，程序会暂停转发。例如，蓝牙耳机和 Mac 同时连在 X230 上，就可能出现 Mac 显示已连接但无法打字的情况。当前版本仅支持一个接收端。

## 专用模式

如果想把 X230 放在桌面上长期当作蓝牙键鼠，可以选用全屏状态页。它显示时间、电池、蓝牙设备和当前模式，按 X230 本地时间在 07:00 切到浅色、19:00 切到深色。

要为某个服务开启 Beta，可在该服务的 systemd 覆盖配置（drop-in）的 `[Service]` 段添加 `Environment=THINKBOARD_ZH_BETA=1`。状态屏对应系统服务 `thinkboard-panel.service`，桌面通知对应用户服务 `thinkboard.service`。英文系统还需添加 `Environment=THINKBOARD_LANG=zh`。删除 Beta 开关或将其设为 `0` 即可恢复英文。配置在服务下次启动时生效，使用键盘期间请勿重启服务。

tty2 显示中文需要 Pango 和中文字体，例如 Noto Sans CJK（Arch 软件包为 `pango` 和 `noto-fonts-cjk`）。状态屏仅在 tty2 临时补充中文字形，保留原行列数，正常退出时恢复字体。若控制台或字体不支持中文，状态屏会回退到英文，桌面通知仍按键盘服务的 Beta 和语言设置显示。

> [!CAUTION]
> **先保存工作。** `--dedicated` 允许注销桌面。配对期间可先显示状态页。确认 tty2 已在前台且接收端能接收键鼠输入后，程序才请求注销。切屏失败或状态屏退出会退回普通模式。如果桌面在 3 秒后仍在运行，且上述条件仍成立，程序可能强制停止图形会话并结束 tty1 会话。切回普通模式无法找回未保存的内容。

三个选项可以独立使用。下面只预览变更。

```sh
thinkboard setup --dry-run --dedicated --boot --one-seat
```

| 选项 | 影响 |
| --- | --- |
| `--dedicated` | 在空闲的 tty2 启动状态页，配置热键和背光权限。进入专用模式时切屏、静音并阻止休眠。需要 thinkpad_acpi、wpctl 和可用的 PAM 登录配置 |
| `--boot` | 为当前账户开启 systemd linger，允许用户服务在登录前启动。服务启动时仍处于普通模式 |
| `--one-seat` | 关闭当前用户的 WirePlumber 蓝牙座席监控和 BLE MIDI，影响同一账户的其他蓝牙用途。下次登录生效 |

确认后去掉 `--dry-run`，仅保留需要的选项。更改策略、适配器或显式指定的 `--host` 时，请先返回普通模式，执行 `thinkboard uninstall`，再用新参数配置。无需重装 npm 工具。

专用模式仅在保存原输出设备的静音状态后才会静音。如果 PipeWire 暂时不可用或默认输出改变，程序会保留记录，等原输出恢复为默认设备后重试。状态屏仅显示所选适配器。蓝牙电量取自内置电池，无法读取时返回不可用。

## 故障排查

### 怎样立即把键盘切回本机？

先单按 <kbd>ThinkVantage</kbd>。如果模式键无响应，从备用键盘或 SSH 终端执行以下命令，停止由本工具安装的服务。

```sh
thinkboard stop
```

即使安装事务挂起或安装清单损坏，`thinkboard stop` 仍能停止可确认归属的服务，并保留恢复记录。若 CLI 不可用或无法识别服务，先用 `systemctl --user cat thinkboard.service` 确认服务确实属于 ThinkBoard，再用 `systemctl --user stop thinkboard.service`。需要重新启动时运行 `thinkboard start`，然后用 `thinkboard status` 确认模式。

### 更换自动记录的接收端

断线、丢失旧电脑或解除蓝牙绑定都不会自动信任新电脑。先切回普通模式，让旧电脑断开连接。旧电脑丢失时，请在 X230 的蓝牙设置中移除它的绑定。然后运行以下命令。

```sh
thinkboard stop
thinkboard forget-host
thinkboard start
```

这只清除所选适配器上自动记录的接收端，不会删除蓝牙绑定，也不会更改显式配置的 `--host`。双击模式键重新配对。

### Mac 已连接，但键鼠没有反应

先查看 `thinkboard status`。如果处于 `normal`，单按模式键。如果处于 `Bluetooth keyboard`，确认同一适配器只连接了目标 Mac，然后等待键盘和鼠标都就绪。若仍有问题，切回本机并运行 `thinkboard doctor`。

### 预检要求选择适配器，或者提示旧版冲突

- 多块蓝牙适配器时，可以用 `thinkboard doctor --adapter hci0` 检查指定适配器。首次配置时给 `setup` 加上相同参数。请按实际编号替换 `hci0`。
- 如果 `thinkboard doctor` 提示旧版冲突，请保留原服务和配置。即使旧服务已停止，也可能在下次登录时重新接管键盘。

### 安装或卸载中断了

回到普通模式后运行 `thinkboard recover`。如果工具提示文件被手动修改，先核对差异。请保留 `~/.local/share/thinkboard/` 和 `/var/lib/thinkboard-rc/state.json` 供本机恢复，避免公开这些文件、原始日志或按键内容。

## 更新

先切回普通模式并保存工作。用上面的命令安装新 CLI，然后运行 `thinkboard setup --dry-run` 和 `thinkboard setup`。若受管文件与配置相同，工具检查系统文件后跳过重装和重启。实际升级会更新键鼠服务，并在专用模式下同步重启运行中的状态屏。用 `thinkboard status` 核实服务版本与模式。

## 卸载

先切回普通模式，撤销服务和设备授权，最后移除 npm 工具。系统蓝牙绑定和本机接收端选择会保留。

```sh
thinkboard uninstall --dry-run
thinkboard uninstall
npm uninstall --global --prefix "$HOME/.local" thinkboard
```

如果已提前删除 npm 工具，仍可用安装时保留的副本撤销系统配置。

```sh
node "$HOME/.local/share/thinkboard/bin/thinkboard.cjs" uninstall
```

## 从源码构建

Node.js CLI 管理安装、服务和卸载，没有第三方 npm 依赖。实际转发由 Python 读取 Linux evdev 事件，经 BlueZ 的 HID over GATT Profile（HOGP）发送给接收端。日常运行无需保持终端窗口打开。

在源码根目录执行以下命令。引擎测试需要 Linux、PyGObject、`dbus-run-session`、`timeout` 和可用的终端描述。

```sh
npm ci --offline --ignore-scripts --no-audit --no-fund
npm run build
npm test
npm run test:engine
npm run bundle
```

`bundle` 会核对包内文件，在临时目录执行离线安装和卸载，并将安装包及 SHA-256 校验文件写入 `dist/`。如果从源码开始安装，进入 `dist/` 后按[快速安装](#快速安装)中的步骤操作。

当前候选版通过了模拟输入、私有 D-Bus 通信、终端绘制和本地安装包测试。全新系统上的实际授权与卸载、真实蓝牙配对、音频使用后的重连及实体屏幕切换仍待验证。

## 许可

ThinkBoard 采用 [MIT + NO CLAUDE（MITNC-1.0）](LICENSE)，标识符为 `LicenseRef-MITNC-1.0`。这是带排除条款的源码可用许可。使用、修改或再分发前，请阅读随包提供的完整条款。
