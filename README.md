# Desktop Hardware Monitor / 桌面硬件监控

一个适用于 Linux GNOME 桌面的透明硬件监控小组件。它把本机与远程开发机的温度、处理器负载、显存/内存、磁盘和网络集中显示在桌面上，并提供图形化设置、透明度调节、登录自启动和远程电源控制。

![桌面硬件监控界面](docs/screenshot.png)

## 功能

- **CPU**：封装与核心温度、总占用、I/O 等待、当前/峰值频率、1 分钟负载和逻辑核心数。
- **NVIDIA GPU**：温度、利用率、核心频率、显存用量/带宽、功耗和显存频率；没有 NVIDIA 驱动时自动显示为不可用。
- **内存**：内存总量、已用、可用、缓存以及 Swap。
- **存储**：根分区容量、系统盘实时读写、忙碌率和可检测到的 NVMe 温度。
- **网络**：物理网卡总流量拆分为直连和本地代理进程流量，并显示 Wi-Fi 信号与温度（硬件支持时）。
- **风扇**：兼容 HP OMEN `hp-wmi` 接口时支持自动、智能增强和全速；默认采用安全的自动模式。
- **桌面体验**：透明背景、25%–95% 透明度、拖动定位、右键刷新/关闭、应用图标、图形控制面板和登录自启动。
- **远程开发机**：通过 SSH 显示在线状态、CPU、GPU、显存、内存、系统盘和数据盘；开关机操作只放在设置窗口，避免桌面误触。

本机数据从 `/proc`、`/sys`、`ss` 和可选的 `nvidia-smi` 读取。远程监控只运行固定的只读采集脚本；密码和 AutoDL Token 保存到 GNOME 系统密钥环，不写入设置文件。程序没有遥测或数据上传。

## 支持范围

| 项目 | 支持情况 |
| --- | --- |
| Ubuntu 22.04/24.04、Debian 系 GNOME X11 | 推荐，安装脚本可自动安装 GTK、Secret Service 与 SSH 依赖 |
| 其他带 GTK 3 与 PyGObject 的 Linux | 监控程序通常可用，依赖可能需要手动安装 |
| GNOME Wayland | 可运行；桌面置底和拖动位置受合成器限制 |
| NVIDIA GPU | 需要主机已安装可用的 NVIDIA 驱动与 `nvidia-smi` |
| AMD/Intel GPU 详细指标 | 当前版本不支持，CPU/内存/磁盘/网络不受影响 |
| HP OMEN 风扇控制 | 仅在检测到兼容的 `hp-wmi` `pwm1_enable` 接口后安装 |

## 安装

在 Ubuntu/Debian GNOME 桌面打开终端：

```bash
git clone https://github.com/AwesomePeiweiPan/Monitor.git
cd Monitor
./install.sh
```

安装器会：

1. 检查并按需安装 `python3`、PyGObject、GTK 3 与 `iproute2`；系统包安装需要输入 `sudo` 密码。
2. 把程序和图标安装到当前用户的 `~/.local` 目录。
3. 启用用户级 systemd 服务，登录桌面后自动启动。
4. 仅在兼容 HP OMEN 电脑上安装最小权限的风扇控制服务。

安装选项：

```text
--no-start    只安装，不立即启动或设置自启动
--no-fan      不安装可选风扇服务
--skip-deps   跳过 apt 依赖检查
```

## 使用

- 在应用菜单搜索“桌面硬件监控”，点击图标打开控制面板。
- 控制面板可开启/关闭小组件、切换登录自启动、调节背景透明度、选择风扇模式，以及配置开发机连接。
- 在小组件上按住鼠标左键可拖动；右键可立即刷新、打开控制面板或关闭本次显示。
- “关闭小组件”只结束当前进程；若不希望下次登录启动，请在控制面板关闭“登录后自动启动”。

### 远程开发机与 AutoDL

- 默认 SSH 主机别名为 `autodl-4090`。用户名、端口和私钥留空时沿用 `~/.ssh/config`；也可在控制面板的“开发机”页覆盖。
- SSH 密码可选。密码与 AutoDL Authorization Token 只保存到系统密钥环，设置文件只保存主机、端口、私钥路径和实例 UUID 等非秘密配置。
- 远程关机只在“硬件监控设置 → 开发机”中提供，通过 SSH 执行 AutoDL 官方支持的 `/usr/bin/shutdown`，执行前会再次确认。
- 远程开机也只在设置窗口提供，需要 AutoDL 实例 UUID 和 Authorization Token。`pro-` 实例使用官方 Pro 开发者 API；普通容器实例使用控制台接口，若平台接口发生变化会在面板上明确显示失败，不会回退到其他操作。
- 开机会开始计费，关机会终止远程任务，所以两个操作都有确认对话框。“释放实例”不在功能范围内。

可从命令行做一次只读连接测试：

```bash
python3 src/monitor.py --probe-remote
```

### 风扇模式

- **自动 / 低温停转**：把控制权交回电脑固件，保留厂商温控与过热保护，也是默认模式。
- **智能增强**：CPU/GPU 最高温度达到 75°C 时全速，降到 65°C 后恢复自动，避免临界点频繁切换。
- **全速**：强制使用兼容接口的全速模式，噪音和功耗会增加。

不提供强制关闭风扇，因为绕过固件温控可能损坏硬件。退出或卸载风扇服务时会恢复自动模式。

### 直连与代理网速

程序先读取默认物理网卡的总收发字节，再通过 `ss` 统计当前用户本地代理监听端口所对应进程的外连 TCP 字节：

- “代理”表示经过该代理进程的对外连接流量。
- “直连”是物理网卡总流量减去代理进程流量。
- 如果 SpeedCat、Clash 等代理软件内部再次选择 DIRECT，这部分仍会被归入“代理”，因为操作系统只看到连接由代理进程发起。
- UDP、内核转发、容器/虚拟网卡和权限不可见的连接可能无法精确拆分，因此这些数字用于实时判断趋势，不等同于运营商测速。

## 卸载

```bash
cd Monitor
./uninstall.sh
```

默认保留个人透明度和风扇偏好。连设置一起删除：

```bash
./uninstall.sh --purge
```

## 故障排查

查看小组件状态和日志：

```bash
systemctl --user status desktop-hardware-monitor.service
journalctl --user -u desktop-hardware-monitor.service -n 100 --no-pager
```

在兼容 HP OMEN 电脑上查看风扇服务：

```bash
sudo systemctl status desktop-hardware-monitor-fan.service
sudo journalctl -u desktop-hardware-monitor-fan.service -n 100 --no-pager
```

常见问题：

- **没有 GPU 数据**：先确认 `nvidia-smi` 能在终端正常输出。
- **没有温度项**：传感器由 Linux 内核驱动暴露；可用 `ls /sys/class/hwmon` 检查。
- **看不到代理流量**：确认桌面系统代理已开启，或在启动环境中设置 `HTTP_PROXY`、`HTTPS_PROXY`、`ALL_PROXY`；还需保证代理核心与小组件属于同一用户。
- **Wayland 下不能固定在桌面底层**：这是桌面合成器的窗口管理限制，建议在 X11 会话使用。

## 开发与许可

程序使用 Python 3、GTK 3、libsecret 和 OpenSSH，不需要通过 pip 安装 Python 包。源码语法检查：

```bash
python3 -m py_compile src/monitor.py src/fan_controller.py
bash -n install.sh uninstall.sh
```

项目采用 [MIT License](LICENSE)。欢迎提交 Issue 与改进建议。

---

## English quick start

Desktop Hardware Monitor is a transparent GTK 3 widget for Linux GNOME. It shows CPU/GPU temperatures and load, memory, disk I/O, direct/proxy network throughput, Wi-Fi status, and optional HP OMEN fan modes. Data stays local and no telemetry is collected.

```bash
git clone https://github.com/AwesomePeiweiPan/Monitor.git
cd Monitor
./install.sh
```

Ubuntu/Debian GNOME on X11 is the recommended environment. Open **Desktop Hardware Monitor** from the application menu to control the widget, autostart, opacity, and compatible fan modes. See the Chinese sections above for compatibility and troubleshooting details.
