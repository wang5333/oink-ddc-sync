# oink-ddc-sync

[![CI](https://github.com/wang5333/oink-ddc-sync/actions/workflows/ci.yml/badge.svg)](https://github.com/wang5333/oink-ddc-sync/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)

> **Unofficial companion tool for [Oink](https://github.com/oinkvm/oink).**
> This is an independent third-party project. It makes **zero modifications** to Oink's source code and is not affiliated with or endorsed by Oink.

Event-driven **single-side DDC/CI monitor input switching** + **silent cursor centering** for a **macOS + Windows** setup sharing one physical external monitor with [Oink](https://github.com/oinkvm/oink).

[中文文档 (README.zh-CN.md)](./README.zh-CN.md)

---

## What It Solves

When a Mac and a Windows PC share the same physical monitor (e.g., Mac on DP2 / USB-C, Windows on DP1 / HDMI) alongside Oink's layout profiles:

1. **Event-Driven Oink Layout → Monitor Input (millisecond response, zero background DDC polling)**
   Watches Oink's local `layout-profiles-v2/*.json` files and decodes RFC 8949 `catalog_cbor` (key `4`: active profile ID, key `5`: profile list). Switching Oink's layout profile immediately triggers a single DDC/CI input write (VCP `0x60`). The daemon **never** polls `m1ddc get input` in the background, keeping the monitor's I2C/AUX bus completely quiet when idle.
2. **Strict Single-Side DDC Write (prevents black-screen collisions)**
   If both machines send VCP `0x60` when a layout switches, many monitors enter a double re-handshake and black-screen flicker. By default (`single_side_ddc: true`):
   - **macOS** *only* sends DDC when switching **Mac → Windows** (`m1ddc`), and **never** writes DDC when switching back to Mac.
   - **Windows** *only* sends DDC when switching **Windows → Mac** (Win32 `dxva2.dll`), and **never** writes DDC when switching to Windows.
3. **Silent Cursor Centering (zero toast popups)**
   - Switching to **macOS**: calls `oink-agent return-pointer-home` (silently recalls focus without the "pointer locked" toast caused by `lock_focus_to`) and warps the pointer to the center of the shared display via CoreGraphics (`CGWarpMouseCursorPosition` + `CGEventPost`).
   - Switching to **Windows**: calls `oink-agent.exe return-pointer-home` and centers the pointer on the shared display via Win32 (`SetCursorPos` + `mouse_event`).

---

## Architecture

```text
┌─────────────────────────────────────────────────────────────────────────┐
│                    Shared Physical Monitor (DDC/CI)                     │
│             Port A (e.g. DP2 = 16)       Port B (e.g. DP1 = 15)         │
└────────────────────────▲───────────────────────────▲────────────────────┘
                         │ m1ddc                     │ dxva2.dll
                         │ (ONLY writes Mac->Win;    │ (ONLY writes Win->Mac)
                         │  zero background polling) │
┌────────────────────────┴──────────────┐ ┌──────────┴────────────────────┐
│  macOS: macos/oink_ddc_sync.py        │ │ Windows: windows/oink-ddc-sync│
│  • Watches layout-profiles-v2/*.json  │ │ • Watches layout-profiles-v2  │
│  • Decodes RFC 8949 catalog_cbor      │ │ • Decodes RFC 8949 catalog_cbor
│  • On Shared-Win: write VCP 0x60      │ │ • On Shared-Mac: write VCP 60 │
│  • On Shared-Mac: skip DDC +          │ │ • On Shared-Win: skip DDC +   │
│    `return-pointer-home` + CG warp    │ │   `return-pointer-home` +     │
│                                       │ │   SetCursorPos center         │
└───────────────────────────────────────┘ └───────────────────────────────┘
```

---

## Prerequisites

1. **[Oink](https://github.com/oinkvm/oink)** installed and paired between your Mac and Windows machine, with two saved layout profiles (for example: `Shared-Mac` and `Shared-Win`) where the inactive machine's copy of the shared screen is hidden.
2. **DDC/CI enabled** in your monitor's OSD menu.
3. **macOS**:
   - macOS built-in `python3` (no pip packages required — standard library only).
   - **[`m1ddc`](https://github.com/waydabber/m1ddc)** installed separately for Apple Silicon DDC/CI support:
     ```bash
     brew install waydabber/m1ddc/m1ddc
     ```
4. **Windows**:
   - Built-in Windows PowerShell 5.1+ (no extra dependencies; uses native `user32.dll` and `dxva2.dll`).

---

## Quick Start

### Step 1: Detect Your Monitor & Oink Layouts

**macOS:**
```bash
python3 macos/oink_ddc_sync.py --detect
```

**Windows (PowerShell):**
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\windows\oink-ddc-sync.ps1 -Detect
```

Common DDC/CI VCP `0x60` input codes:

| Port | Code |
| :--- | :--- |
| DisplayPort 1 (DP1) | `15` |
| DisplayPort 2 (DP2) | `16` |
| HDMI 1 | `17` |
| HDMI 2 | `18` |
| USB-C / DP Alt | `27` |

> Some LG monitors use `input-alt` in `m1ddc` (`DP1=208, DP2=209, HDMI1=144, HDMI2=145, USB-C=210`). You can set `"inputs": { "control": "input-alt" }` in `config.json`.

### Step 2: Install on macOS

```bash
./macos/install.sh
```

If `~/.config/oink-ddc-sync/config.json` does not exist yet, the installer launches the interactive `--init` wizard automatically, validates the config, installs the daemon to `~/.local/bin/oink-ddc-sync`, and registers a LaunchAgent (`io.github.oink-ddc-sync`).

To uninstall:
```bash
./macos/uninstall.sh             # keeps ~/.config/oink-ddc-sync/
./macos/uninstall.sh --purge-config
```

### Step 3: Install on Windows

Double-click `windows\install.bat` (or run from PowerShell):
```powershell
.\windows\install.bat
```

It launches the interactive `-Init` wizard if `%LOCALAPPDATA%\oink-ddc-sync\config.json` does not exist (or reuses a `config.json` copied from your Mac into the repo root), installs the script to `%LOCALAPPDATA%\oink-ddc-sync\`, and registers a hidden Startup launcher.

To uninstall:
```powershell
.\windows\uninstall.bat
# or remove config as well:
powershell -NoProfile -ExecutionPolicy Bypass -File .\windows\uninstall.ps1 -PurgeConfig
```

---

## Configuration Reference (`config.json`)

Start from [`config.example.json`](./config.example.json) or generate one with `--init` / `-Init`. Both platforms share the exact same schema:

| Key | Description |
| :--- | :--- |
| `layouts.mac` | Oink layout profile name when the shared monitor displays macOS |
| `layouts.windows` | Oink layout profile name when the shared monitor displays Windows |
| `layouts.fallback_profile_ids` | Optional fallback profile IDs if `oink-agent` lookup by name fails |
| `inputs.mac` / `inputs.windows` | DDC/CI VCP `0x60` input codes for each host |
| `inputs.control` | `m1ddc` control name (`"input"` by default, or `"input-alt"` for select LG displays) |
| `macos.display_selector` | Selector from `m1ddc display list` (UUID, index, `serial=...`, or blank for single external display) |
| `macos.single_side_ddc` / `windows.single_side_ddc` | Keep `true` so only the active host writes VCP `0x60` (prevents black-screen collisions) |
| `macos.center_cursor` / `windows.center_cursor` | Silently call `return-pointer-home` + warp cursor to the center of the shared monitor (default: `true`) |
| `macos.read_wait_ms` | Optional `m1ddc --read-wait` delay in ms (0 = m1ddc default 50ms) |
| `windows.monitor_match` | Optional substring matching Win32 monitor `DeviceID`, `DeviceString`, or description (blank = auto-match by current Windows input code / primary monitor) |
| `timing.*` | Local file watch interval (`poll_interval_sec: 0.15`), cursor recall/warp delays (`0.25s` / `0.10s`). Legacy v0.1.0 reverse-sync keys (`enable_reverse_sync`, `ddc_probe_interval_sec`, etc.) are safely ignored. |

---

## Practical Tips & Pitfalls (Tested in Production)

1. **Disable Oink's "Sync System Arrangement" (`sync_system_arrangement`) on macOS**
   Once your physical display arrangement is fixed in macOS System Settings, turn off Oink's *Sync System Arrangement* option. Otherwise every layout switch triggers macOS `CGCompleteDisplayConfiguration`, causing a 1.5–2 second full-screen fade-to-black on every switch. Oink natively supports crossing across hidden-screen gaps to reach the other computer.
2. **Close the Oink Settings / Main Window When Idle**
   Leaving only the background `oink-backend` running (instead of keeping the WebKit UI window open) avoids unnecessary CPU/GPU usage from window redraws.
3. **Why Not Write DDC From Both Sides?**
   When Oink syncs a layout switch to both machines almost simultaneously, dual-side VCP `0x60` writes race on the monitor's I2C/AUX bus and trigger a second link re-handshake (black screen). Keeping `single_side_ddc: true` eliminates this completely.
4. **Why Background `m1ddc get input` Polling Was Removed (v0.2.0)**
   In real-world testing under macOS system load, polling `m1ddc get input` every 1.5s intermittently times out or returns `DDC communication failure`. Treating those transient read errors as a physical input switch causes Oink to flip layouts back and forth (repeated black screens as Windows keeps switching inputs) and can even drop the external DisplayPort link. As of `v0.2.0`, the daemon is strictly event-driven on Oink layout file changes and never polls the DDC bus in the background (`--probe-once` remains available for manual one-shot diagnostics).
5. **Testing DDC Manually**
   - macOS: `python3 macos/oink_ddc_sync.py --switch-now 15` and `--probe-once`
   - Windows: `powershell -NoProfile -ExecutionPolicy Bypass -File .\windows\oink-ddc-sync.ps1 -SwitchNow 16`

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## License

[MIT](./LICENSE).
`m1ddc` is a separate third-party tool maintained at [waydabber/m1ddc](https://github.com/waydabber/m1ddc) and is not bundled in this repository.
