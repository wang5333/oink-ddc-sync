# oink-ddc-sync

> **非官方第三方配套工具（Unofficial companion tool for [Oink](https://github.com/oinkvm/oink)）。**
> 本项目为独立开源的外挂伴侣工具，**零改动 Oink 源码**，不代表也不以 Oink 官方名义推广。

为 **macOS + Windows 共用同一块物理显示器** 的 [Oink](https://github.com/oinkvm/oink) 用户提供 **纯事件驱动的单边 DDC/CI 自动切输入源** 与 **切屏后静默居中鼠标** 功能。

[English Documentation (README.md)](./README.md)

---

## 核心功能与设计亮点

当你有一台 Mac 和一台 Windows 共用同一块外接物理显示器（例如 Mac 接 DP2 / USB-C，Windows 接 DP1 / HDMI），并在 Oink 中建好了两套布局预设（例如 `Shared-Mac` 与 `Shared-Win`）时，本工具可实现近乎硬件 KVM 的体验：

1. **纯事件驱动：Oink 布局 → 显示器 DDC/CI（毫秒级响应，零后台 DDC 轮询）**
   仅监听 Oink 本地 `layout-profiles-v2/*.json` 文件变化并解析 RFC 8949 `catalog_cbor`（key `4` 为当前激活 profile ID，key `5` 为 profile 列表）。只有在你主动切换 Oink 布局时才发送一次输入源切换（VCP `0x60`）；守护进程**绝不在后台定时轮询 `m1ddc get input`**，平时对显示器 DDC/I2C 总线零打扰。
2. **严格单边写 DDC 防黑屏撞车（实测关键避坑）**
   如果在布局切换时双端同时写 VCP `0x60`，极易触发显示器 I2C/AUX 总线竞争导致二次重握手黑屏。默认开启 `single_side_ddc: true`：
   - **macOS 端**：只在切到 Windows 布局时写 Windows 输入口，切回 Mac 时**绝不写 DDC**（完全交给 Windows `dxva2.dll` 切回 Mac 口）。
   - **Windows 端**：只在切回 Mac 布局时写 Mac 输入口，切去 Windows 时**绝不写 DDC**（完全交给 macOS `m1ddc` 切去 Win 口）。
3. **切屏后静默把光标放到共用大屏正中（零弹窗通知）**
   - 切回 **macOS**：调用 `oink-agent return-pointer-home`（静默召回焦点，不会像 `lock_focus_to` 那样弹「已锁定指针」通知）+ CoreGraphics `CGWarpMouseCursorPosition` / `CGEventPost` 将光标移至共用大屏中央。
   - 切去 **Windows**：调用 `oink-agent.exe return-pointer-home` + Win32 `SetCursorPos` / `mouse_event` 将光标移至共用大屏中央。

---

## 工作原理

```text
┌─────────────────────────────────────────────────────────────────────────┐
│                     共用物理显示器（DDC/CI VCP 0x60）                    │
│              Mac 接口（如 DP2 = 16）     Windows 接口（如 DP1 = 15）     │
└────────────────────────▲───────────────────────────▲────────────────────┘
                         │ m1ddc                     │ dxva2.dll
                         │（仅写 Mac→Win，           │（仅写 Win→Mac）
                         │ 零后台 DDC 轮询）          │
┌────────────────────────┴──────────────┐ ┌──────────┴────────────────────┐
│  macOS: macos/oink_ddc_sync.py        │ │ Windows: windows/oink-ddc-sync│
│  • 监听 layout-profiles-v2/*.json     │ │ • 监听 layout-profiles-v2     │
│  • 解码 RFC 8949 catalog_cbor         │ │ • 解码 RFC 8949 catalog_cbor  │
│  • 切去 Win：写 VCP 0x60              │ │ • 切回 Mac：写 VCP 0x60       │
│  • 切回 Mac：跳过 DDC +               │ │ • 切去 Win：跳过 DDC +        │
│    return-pointer-home + 光标居中     │ │   return-pointer-home +       │
│                                       │ │   SetCursorPos 光标居中       │
└───────────────────────────────────────┘ └───────────────────────────────┘
```

---

## 前置条件

1. 双端已安装并配对 **[Oink](https://github.com/oinkvm/oink)**，且建好了两套布局预设（例如 `Shared-Mac` 与 `Shared-Win`，分别在对应布局里隐藏另一台电脑的共用屏）。
2. 显示器 OSD 菜单中已开启 **DDC/CI**。
3. **macOS 端**：
   - 使用系统自带 `python3`（纯标准库，零第三方 Python 依赖）。
   - 需另行安装 Apple Silicon DDC/CI 命令行工具 **[`m1ddc`](https://github.com/waydabber/m1ddc)**：
     ```bash
     brew install waydabber/m1ddc/m1ddc
     ```
4. **Windows 端**：
   - 使用系统自带 PowerShell 5.1+（零额外依赖，直接调用 Win32 `user32.dll` / `dxva2.dll`）。

---

## 快速开始

### 第 1 步：自动探测显示器与 Oink 布局名

**macOS：**
```bash
python3 macos/oink_ddc_sync.py --detect
```

**Windows（PowerShell）：**
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\windows\oink-ddc-sync.ps1 -Detect
```

常见 DDC/CI VCP `0x60` 输入源编号参考：

| 接口 | 编号 |
| :--- | :--- |
| DisplayPort 1 (DP1) | `15` |
| DisplayPort 2 (DP2) | `16` |
| HDMI 1 | `17` |
| HDMI 2 | `18` |
| USB-C / DP Alt | `27` |

> 部分 LG 显示器在 `m1ddc` 中需要使用 `input-alt`（`DP1=208, DP2=209, HDMI1=144, HDMI2=145, USB-C=210`），可在 `config.json` 中将 `inputs.control` 改为 `"input-alt"`。

### 第 2 步：在 macOS 上安装

```bash
./macos/install.sh
```

安装脚本会自动检查 `m1ddc`、在缺少 `~/.config/oink-ddc-sync/config.json` 时启动交互式 `--init` 配置向导、校验配置、安装守护脚本到 `~/.local/bin/oink-ddc-sync`，并动态生成与加载 LaunchAgent（`io.github.oink-ddc-sync`）。

卸载：
```bash
./macos/uninstall.sh               # 保留 ~/.config/oink-ddc-sync/
./macos/uninstall.sh --purge-config
```

### 第 3 步：在 Windows 上安装

双击运行 `windows\install.bat`（或在 PowerShell 中执行）：
```powershell
.\windows\install.bat
```

若 `%LOCALAPPDATA%\oink-ddc-sync\config.json` 尚不存在，会自动复用仓库根目录下的 `config.json`（也可直接从 Mac 拷贝过来），或启动交互式 `-Init` 向导生成配置，随后自动注册开机静默自启并立即在后台启动。

卸载：
```powershell
.\windows\uninstall.bat
# 如需连同配置一起清理：
powershell -NoProfile -ExecutionPolicy Bypass -File .\windows\uninstall.ps1 -PurgeConfig
```

---

## 配置说明（`config.json`）

可参考 [`config.example.json`](./config.example.json) 或通过 `--init` / `-Init` 向导自动生成，双端共用同一套配置格式：

| 字段 | 说明 |
| :--- | :--- |
| `layouts.mac` | 共用显示器切给 Mac 时的 Oink 布局名 |
| `layouts.windows` | 共用显示器切给 Windows 时的 Oink 布局名 |
| `layouts.fallback_profile_ids` | 可选兜底 Profile ID（默认留空，运行时通过 `oink-agent` 按名称动态解析） |
| `inputs.mac` / `inputs.windows` | 两端对应的 DDC/CI VCP `0x60` 输入源编号 |
| `inputs.control` | `m1ddc` 控制名（默认 `"input"`，部分 LG 显示器可改为 `"input-alt"`） |
| `macos.display_selector` | `m1ddc display list` 输出的显示器 UUID/编号（仅有一块外接屏时也可留空） |
| `macos.single_side_ddc` / `windows.single_side_ddc` | 严格单边写 DDC 开关（强烈建议保持 `true`，防止双口撞车黑屏） |
| `macos.center_cursor` / `windows.center_cursor` | 切屏后是否静默 `return-pointer-home` 并居中鼠标（默认 `true`） |
| `macos.read_wait_ms` | 可选 `m1ddc --read-wait` 毫秒数（`0` 表示沿用 `m1ddc` 默认 50ms） |
| `windows.monitor_match` | 可选匹配子串（匹配 Win32 `DeviceID` / `DeviceString` / 物理显示器描述；留空则自动按当前 Win 输入口或主屏匹配） |
| `timing.*` | 本地布局文件监听间隔（`poll_interval_sec: 0.15`）及光标居中延迟（`0.25s` / `0.10s`）；旧版 v0.1.0 反向同步字段（如 `enable_reverse_sync`、`ddc_probe_interval_sec`）会被安全忽略 |

---

## 实测避坑指南

1. **建议在 macOS 端固定物理屏幕排列后，关闭 Oink 的「同步系统排列」（`sync_system_arrangement`）**
   开启该选项时，每次切布局都会触发 macOS `CGCompleteDisplayConfiguration`，导致整屏淡黑 1.5~2 秒。关闭后即可秒切且零黑屏，Oink 原生支持跨过隐藏屏幕缝隙直接切去对端电脑。
2. **日常关闭 Oink 设置/主界面窗口，仅保留后台 `oink-backend`**
   长期开着 Oink 的 WebKit 主界面窗口会带来额外的窗口重绘 CPU/GPU 占用，关掉窗口后后台服务照常工作且更省电流畅。
3. **为什么要坚持单边写 DDC？**
   Oink 布局状态会几乎同时同步到双端，如果 Mac 和 Windows 在同一时刻都向显示器发送 VCP `0x60`，极易触发总线冲突与二次重握手黑屏。只由「当前正在显示的那一端」发指令切走，稳定性大幅提升。
4. **为什么绝不在后台定时轮询 `m1ddc get input`？（v0.2.0 重要避坑）**
   实测发现，在 macOS 系统负载较高时，每 1.5 秒轮询一次 `m1ddc get input` 会频繁超时或偶发 `DDC communication failure`。若将此类通信异常误判为显示器物理切源，会导致 Oink 在 Mac/Win 布局间反复自动乱切（进而触发 Windows 端不断切源引发黑屏），高频率读 DDC 总线甚至可能导致外接 DP 显示器直接掉线。因此自 `v0.2.0` 起彻底移除后台 DDC 定时轮询，仅在 Oink 布局文件变化时事件触发单次切源（`--probe-once` 仅保留作手动一次性诊断命令）。
5. **手动测试 DDC 切换与诊断**
   - macOS：`python3 macos/oink_ddc_sync.py --switch-now 15`、`python3 macos/oink_ddc_sync.py --probe-once`
   - Windows：`powershell -NoProfile -ExecutionPolicy Bypass -File .\windows\oink-ddc-sync.ps1 -SwitchNow 16`

---

## 运行单元测试

```bash
python3 -m unittest discover -s tests -v
```

---

## 开源协议

本项目基于 [MIT License](./LICENSE) 开源。
`m1ddc` 为独立第三方工具（[waydabber/m1ddc](https://github.com/waydabber/m1ddc)），本仓库不包含其二进制文件，macOS 用户请按文档自行安装。
