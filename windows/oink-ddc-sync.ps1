<#
.SYNOPSIS
    oink-ddc-sync (Windows): Oink layout -> shared monitor DDC/CI input sync + silent cursor centering.
    Unofficial companion tool for Oink (https://github.com/oinkvm/oink).

.DESCRIPTION
    Watches %LOCALAPPDATA%\Oink\layout-profiles-v2\*.json (RFC 8949 catalog_cbor).
    With single_side_ddc enabled (default), Windows ONLY writes the Mac input code
    via dxva2.dll when switching to the Mac layout, and never writes DDC when
    switching to the Windows layout (macOS handles Mac->Win via m1ddc), avoiding
    dual-port VCP 0x60 collisions and black-screen re-handshakes.
    When switching to the Windows layout, calls `oink-agent.exe return-pointer-home`
    and centers the cursor on the shared display silently.
#>

param(
    [string]$ConfigPath = "",
    [switch]$Detect,
    [switch]$Init,
    [switch]$Validate,
    [int]$SwitchNow = 0,
    [string]$MonitorMatch = ""
)

$ErrorActionPreference = "Stop"
$ScriptVersion = "0.1.0"
$DefaultProfileSentinel = "(default)"

Add-Type -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

public class OinkMonitorInfo
{
    public int Index { get; set; }
    public string DeviceName { get; set; }
    public string DeviceId { get; set; }
    public string DeviceString { get; set; }
    public string PhysicalDescription { get; set; }
    public string Bounds { get; set; }
    public bool IsPrimary { get; set; }
    public int CurrentInput { get; set; }
}

public class OinkProfileEntry
{
    public string IdHex { get; set; }
    public string Name { get; set; }
    public bool IsDefault { get; set; }
    public bool IsActive { get; set; }
}

public static class OinkDdcHelper
{
    private const byte VCP_INPUT_SOURCE = 0x60;

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Auto)]
    public struct MONITORINFOEX
    {
        public int cbSize;
        public RECT rcMonitor;
        public RECT rcWork;
        public uint dwFlags;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)]
        public string szDevice;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct RECT { public int Left, Top, Right, Bottom; }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Auto)]
    public struct DISPLAY_DEVICE
    {
        public int cb;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)]
        public string DeviceName;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)]
        public string DeviceString;
        public uint StateFlags;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)]
        public string DeviceID;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)]
        public string DeviceKey;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct PHYSICAL_MONITOR
    {
        public IntPtr hPhysicalMonitor;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)]
        public string szPhysicalMonitorDescription;
    }

    private delegate bool MonitorEnumProc(IntPtr hMonitor, IntPtr hdcMonitor, IntPtr lprcMonitor, IntPtr dwData);

    [DllImport("user32.dll")]
    private static extern bool EnumDisplayMonitors(IntPtr hdc, IntPtr lprcClip, MonitorEnumProc lpfnEnum, IntPtr dwData);

    [DllImport("user32.dll", CharSet = CharSet.Auto)]
    private static extern bool GetMonitorInfo(IntPtr hMonitor, ref MONITORINFOEX lpmi);

    [DllImport("user32.dll", CharSet = CharSet.Auto)]
    private static extern bool EnumDisplayDevices(string lpDevice, uint iDevNum, ref DISPLAY_DEVICE lpDisplayDevice, uint dwFlags);

    [DllImport("dxva2.dll", SetLastError = true)]
    private static extern bool GetNumberOfPhysicalMonitorsFromHMONITOR(IntPtr hMonitor, out uint pdwNumberOfPhysicalMonitors);

    [DllImport("dxva2.dll", SetLastError = true)]
    private static extern bool GetPhysicalMonitorsFromHMONITOR(IntPtr hMonitor, uint dwPhysicalMonitorArraySize, [Out] PHYSICAL_MONITOR[] pPhysicalMonitorArray);

    [DllImport("dxva2.dll", SetLastError = true)]
    private static extern bool DestroyPhysicalMonitors(uint dwPhysicalMonitorArraySize, PHYSICAL_MONITOR[] pPhysicalMonitorArray);

    [DllImport("dxva2.dll", SetLastError = true)]
    private static extern bool SetVCPFeature(IntPtr hMonitor, byte bVCPCode, uint dwNewValue);

    [DllImport("dxva2.dll", SetLastError = true)]
    private static extern bool GetVCPFeatureAndVCPFeatureReply(IntPtr hMonitor, byte bVCPCode, IntPtr pvct, out uint pdwCurrentValue, out uint pdwMaximumValue);

    [DllImport("user32.dll")]
    private static extern bool SetCursorPos(int X, int Y);

    [DllImport("user32.dll")]
    private static extern void mouse_event(uint dwFlags, int dx, int dy, uint dwData, UIntPtr dwExtraInfo);

    private static bool MatchesMonitor(string matchSubstr, string devId, string devString, string physDesc)
    {
        if (string.IsNullOrEmpty(matchSubstr)) return false;
        if (!string.IsNullOrEmpty(devId) && devId.IndexOf(matchSubstr, StringComparison.OrdinalIgnoreCase) >= 0) return true;
        if (!string.IsNullOrEmpty(devString) && devString.IndexOf(matchSubstr, StringComparison.OrdinalIgnoreCase) >= 0) return true;
        if (!string.IsNullOrEmpty(physDesc) && physDesc.IndexOf(matchSubstr, StringComparison.OrdinalIgnoreCase) >= 0) return true;
        return false;
    }

    public static List<OinkMonitorInfo> ListMonitors()
    {
        var results = new List<OinkMonitorInfo>();
        int idx = 0;
        EnumDisplayMonitors(IntPtr.Zero, IntPtr.Zero, (hMon, hdc, rect, data) =>
        {
            var mi = new MONITORINFOEX { cbSize = Marshal.SizeOf(typeof(MONITORINFOEX)) };
            if (!GetMonitorInfo(hMon, ref mi))
                return true;

            var dd = new DISPLAY_DEVICE { cb = Marshal.SizeOf(typeof(DISPLAY_DEVICE)) };
            string devId = "";
            string devStr = "";
            if (EnumDisplayDevices(mi.szDevice, 0, ref dd, 0))
            {
                devId = dd.DeviceID ?? "";
                devStr = dd.DeviceString ?? "";
            }

            string bounds = string.Format(
                "{0}x{1} at ({2},{3})",
                mi.rcMonitor.Right - mi.rcMonitor.Left,
                mi.rcMonitor.Bottom - mi.rcMonitor.Top,
                mi.rcMonitor.Left,
                mi.rcMonitor.Top
            );
            bool isPrimary = (mi.dwFlags & 1) != 0;

            uint count = 0;
            if (GetNumberOfPhysicalMonitorsFromHMONITOR(hMon, out count) && count > 0)
            {
                var phys = new PHYSICAL_MONITOR[count];
                if (GetPhysicalMonitorsFromHMONITOR(hMon, count, phys))
                {
                    try
                    {
                        for (int i = 0; i < count; i++)
                        {
                            idx++;
                            uint cur = 0, mx = 0;
                            bool gotCur = GetVCPFeatureAndVCPFeatureReply(
                                phys[i].hPhysicalMonitor, VCP_INPUT_SOURCE, IntPtr.Zero, out cur, out mx
                            );
                            results.Add(new OinkMonitorInfo
                            {
                                Index = idx,
                                DeviceName = mi.szDevice ?? "",
                                DeviceId = devId,
                                DeviceString = devStr,
                                PhysicalDescription = phys[i].szPhysicalMonitorDescription ?? "",
                                Bounds = bounds,
                                IsPrimary = isPrimary,
                                CurrentInput = gotCur ? (int)cur : -1
                            });
                        }
                    }
                    finally
                    {
                        DestroyPhysicalMonitors(count, phys);
                    }
                    return true;
                }
            }

            idx++;
            results.Add(new OinkMonitorInfo
            {
                Index = idx,
                DeviceName = mi.szDevice ?? "",
                DeviceId = devId,
                DeviceString = devStr,
                PhysicalDescription = "",
                Bounds = bounds,
                IsPrimary = isPrimary,
                CurrentInput = -1
            });
            return true;
        }, IntPtr.Zero);
        return results;
    }

    public static string CenterCursorOnMonitor(string matchSubstr)
    {
        bool foundTarget = false;
        int targetX = 0, targetY = 0;
        bool foundPrimary = false;
        int primaryX = 0, primaryY = 0;

        EnumDisplayMonitors(IntPtr.Zero, IntPtr.Zero, (hMon, hdc, rect, data) =>
        {
            var mi = new MONITORINFOEX { cbSize = Marshal.SizeOf(typeof(MONITORINFOEX)) };
            if (!GetMonitorInfo(hMon, ref mi))
                return true;
            int cx = (mi.rcMonitor.Left + mi.rcMonitor.Right) / 2;
            int cy = (mi.rcMonitor.Top + mi.rcMonitor.Bottom) / 2;
            if ((mi.dwFlags & 1) != 0)
            {
                foundPrimary = true;
                primaryX = cx;
                primaryY = cy;
            }
            var dd = new DISPLAY_DEVICE { cb = Marshal.SizeOf(typeof(DISPLAY_DEVICE)) };
            string devId = "";
            string devStr = "";
            if (EnumDisplayDevices(mi.szDevice, 0, ref dd, 0))
            {
                devId = dd.DeviceID ?? "";
                devStr = dd.DeviceString ?? "";
            }
            string physDesc = "";
            uint count = 0;
            if (!string.IsNullOrEmpty(matchSubstr) && GetNumberOfPhysicalMonitorsFromHMONITOR(hMon, out count) && count > 0)
            {
                var phys = new PHYSICAL_MONITOR[count];
                if (GetPhysicalMonitorsFromHMONITOR(hMon, count, phys))
                {
                    try
                    {
                        if (count > 0) physDesc = phys[0].szPhysicalMonitorDescription ?? "";
                    }
                    finally
                    {
                        DestroyPhysicalMonitors(count, phys);
                    }
                }
            }
            if (MatchesMonitor(matchSubstr, devId, devStr, physDesc))
            {
                foundTarget = true;
                targetX = cx;
                targetY = cy;
            }
            return true;
        }, IntPtr.Zero);

        if (!foundTarget && foundPrimary)
        {
            foundTarget = true;
            targetX = primaryX;
            targetY = primaryY;
        }
        if (!foundTarget) return "no monitor";

        SetCursorPos(targetX, targetY);
        mouse_event(0x0001, 1, 0, 0, UIntPtr.Zero);
        mouse_event(0x0001, -1, 0, 0, UIntPtr.Zero);
        SetCursorPos(targetX, targetY);
        return string.Format("centered ({0}, {1})", targetX, targetY);
    }

    public static string SwitchInput(uint inputCode, string matchSubstr, uint expectedCurrentCode)
    {
        var logs = new List<string>();
        bool hasExplicitMatch = !string.IsNullOrEmpty(matchSubstr);

        EnumDisplayMonitors(IntPtr.Zero, IntPtr.Zero, (hMon, hdc, rect, data) =>
        {
            var mi = new MONITORINFOEX { cbSize = Marshal.SizeOf(typeof(MONITORINFOEX)) };
            string devId = "";
            string devStr = "";
            bool isPrimary = false;
            if (GetMonitorInfo(hMon, ref mi))
            {
                isPrimary = (mi.dwFlags & 1) != 0;
                var dd = new DISPLAY_DEVICE { cb = Marshal.SizeOf(typeof(DISPLAY_DEVICE)) };
                if (EnumDisplayDevices(mi.szDevice, 0, ref dd, 0))
                {
                    devId = dd.DeviceID ?? "";
                    devStr = dd.DeviceString ?? "";
                }
            }

            uint count = 0;
            if (!GetNumberOfPhysicalMonitorsFromHMONITOR(hMon, out count) || count == 0)
                return true;
            var phys = new PHYSICAL_MONITOR[count];
            if (!GetPhysicalMonitorsFromHMONITOR(hMon, count, phys))
                return true;
            try
            {
                for (int i = 0; i < count; i++)
                {
                    string desc = phys[i].szPhysicalMonitorDescription ?? "";
                    uint cur = 0, mx = 0;
                    bool gotCur = GetVCPFeatureAndVCPFeatureReply(
                        phys[i].hPhysicalMonitor, VCP_INPUT_SOURCE, IntPtr.Zero, out cur, out mx
                    );

                    bool matched = false;
                    if (hasExplicitMatch)
                    {
                        matched = MatchesMonitor(matchSubstr, devId, devStr, desc);
                    }
                    else if (expectedCurrentCode > 0 && gotCur && cur == expectedCurrentCode)
                    {
                        matched = true;
                    }
                    else if (expectedCurrentCode == 0 && isPrimary)
                    {
                        matched = true;
                    }

                    if (matched)
                    {
                        if (gotCur && cur == inputCode)
                        {
                            logs.Add(string.Format("monitor={0} already={1} skip", devId, cur));
                        }
                        else
                        {
                            bool ok = SetVCPFeature(phys[i].hPhysicalMonitor, VCP_INPUT_SOURCE, inputCode);
                            logs.Add(string.Format("monitor={0} desc={1} set={2} ok={3}", devId, desc, inputCode, ok));
                        }
                    }
                }
            }
            finally
            {
                DestroyPhysicalMonitors(count, phys);
            }
            return true;
        }, IntPtr.Zero);

        // Fallback if monitor_match was blank and no monitor reported expectedCurrentCode:
        // try switching the primary monitor directly.
        if (logs.Count == 0 && !hasExplicitMatch && expectedCurrentCode > 0)
        {
            return SwitchInput(inputCode, "", 0);
        }

        return logs.Count > 0 ? string.Join("; ", logs) : "no matching monitor";
    }

    // Minimal RFC 8949 CBOR decoder for Oink layout-profiles-v2 catalog_cbor
    private static ulong ReadUint(byte[] data, ref int pos, int ai)
    {
        if (ai < 24) return (ulong)ai;
        int n = ai == 24 ? 1 : ai == 25 ? 2 : ai == 26 ? 4 : ai == 27 ? 8 : -1;
        if (n < 0) throw new Exception("bad ai " + ai);
        ulong v = 0;
        for (int i = 0; i < n; i++) v = (v << 8) | data[pos++];
        return v;
    }

    private static object Decode(byte[] data, ref int pos)
    {
        byte b = data[pos++];
        int major = b >> 5;
        int ai = b & 0x1F;
        if (major == 0) return ReadUint(data, ref pos, ai);
        if (major == 1) return -1L - (long)ReadUint(data, ref pos, ai);
        if (major == 2)
        {
            if (ai == 31)
            {
                var chunks = new List<byte>();
                while (data[pos] != 0xFF)
                {
                    var part = Decode(data, ref pos) as byte[];
                    if (part != null) chunks.AddRange(part);
                }
                pos++;
                return chunks.ToArray();
            }
            int len = (int)ReadUint(data, ref pos, ai);
            var arr = new byte[len];
            Buffer.BlockCopy(data, pos, arr, 0, len);
            pos += len;
            return arr;
        }
        if (major == 3)
        {
            if (ai == 31)
            {
                var sb = new StringBuilder();
                while (data[pos] != 0xFF)
                {
                    var part = Decode(data, ref pos) as string;
                    if (part != null) sb.Append(part);
                }
                pos++;
                return sb.ToString();
            }
            int len = (int)ReadUint(data, ref pos, ai);
            string s = Encoding.UTF8.GetString(data, pos, len);
            pos += len;
            return s;
        }
        if (major == 4)
        {
            var list = new List<object>();
            if (ai == 31)
            {
                while (data[pos] != 0xFF) list.Add(Decode(data, ref pos));
                pos++;
            }
            else
            {
                int len = (int)ReadUint(data, ref pos, ai);
                for (int i = 0; i < len; i++) list.Add(Decode(data, ref pos));
            }
            return list;
        }
        if (major == 5)
        {
            var dict = new Dictionary<object, object>();
            if (ai == 31)
            {
                while (data[pos] != 0xFF)
                {
                    var k = Decode(data, ref pos);
                    var v = Decode(data, ref pos);
                    dict[k] = v;
                }
                pos++;
            }
            else
            {
                int len = (int)ReadUint(data, ref pos, ai);
                for (int i = 0; i < len; i++)
                {
                    var k = Decode(data, ref pos);
                    var v = Decode(data, ref pos);
                    dict[k] = v;
                }
            }
            return dict;
        }
        if (major == 6)
        {
            ReadUint(data, ref pos, ai);
            return Decode(data, ref pos);
        }
        if (major == 7)
        {
            if (ai == 25) pos += 2;
            else if (ai == 26) pos += 4;
            else if (ai == 27) pos += 8;
            return null;
        }
        throw new Exception("bad major " + major);
    }

    private static bool BytesEqual(byte[] a, byte[] b)
    {
        if (a == null || b == null || a.Length != b.Length) return false;
        for (int i = 0; i < a.Length; i++) if (a[i] != b[i]) return false;
        return true;
    }

    private static string BytesToHex(byte[] bytes)
    {
        if (bytes == null) return "";
        var sb = new StringBuilder(bytes.Length * 2);
        foreach (byte b in bytes) sb.Append(b.ToString("x2"));
        return sb.ToString();
    }

    public static List<OinkProfileEntry> ListProfiles(string catalogBase64)
    {
        var results = new List<OinkProfileEntry>();
        byte[] raw = Convert.FromBase64String(catalogBase64);
        int pos = 0;
        var cat = Decode(raw, ref pos) as Dictionary<object, object>;
        if (cat == null) return results;
        object activeObj;
        object profsObj;
        if (!cat.TryGetValue((ulong)4, out activeObj) || !cat.TryGetValue((ulong)5, out profsObj)) return results;
        var activeId = activeObj as byte[];
        var profs = profsObj as List<object>;
        if (profs == null) return results;

        foreach (var item in profs)
        {
            var m = item as Dictionary<object, object>;
            if (m == null) continue;
            object pidObj;
            byte[] pid = null;
            if (m.TryGetValue((ulong)1, out pidObj)) pid = pidObj as byte[];
            object nameObj;
            string name = "(default)";
            bool isDef = true;
            if (m.TryGetValue((ulong)2, out nameObj) && nameObj is string && !string.IsNullOrEmpty((string)nameObj))
            {
                name = (string)nameObj;
                isDef = false;
            }
            results.Add(new OinkProfileEntry
            {
                IdHex = BytesToHex(pid),
                Name = name,
                IsDefault = isDef,
                IsActive = activeId != null && BytesEqual(pid, activeId)
            });
        }
        return results;
    }

    public static string ReadActiveProfileName(string catalogBase64)
    {
        foreach (var entry in ListProfiles(catalogBase64))
        {
            if (entry.IsActive) return entry.Name;
        }
        return null;
    }
}
"@

function Show-CommonInputs {
    Write-Output "Common DDC/CI VCP 0x60 input source codes:"
    Write-Output "  15 = DisplayPort 1 (DP1)"
    Write-Output "  16 = DisplayPort 2 (DP2)"
    Write-Output "  17 = HDMI 1"
    Write-Output "  18 = HDMI 2"
    Write-Output "  27 = USB-C / DP Alt"
}

function Resolve-ConfigPath([string]$explicit) {
    if (-not [string]::IsNullOrWhiteSpace($explicit)) {
        return $explicit
    }
    $scriptDir = Split-Path -Parent $PSCommandPath
    $repoRoot = Split-Path -Parent $scriptDir
    $candidates = @(
        (Join-Path (Get-Location).Path "config.json"),
        (Join-Path $env:LOCALAPPDATA "oink-ddc-sync\config.json"),
        (Join-Path $scriptDir "config.json"),
        (Join-Path $repoRoot "config.json")
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath $c)) {
            return $c
        }
    }
    return $null
}

function Get-DefaultProfilesDir {
    return (Join-Path $env:LOCALAPPDATA "Oink\layout-profiles-v2")
}

function Get-DefaultLogPath {
    return (Join-Path $env:LOCALAPPDATA "oink-ddc-sync\oink-ddc-sync.log")
}

function Find-OinkAgentExe([string]$configured) {
    if (-not [string]::IsNullOrWhiteSpace($configured) -and (Test-Path -LiteralPath $configured)) {
        return $configured
    }
    $candidates = @(
        (Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'Oink\oink-agent.exe'),
        (Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Oink\oink-agent.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Oink\oink-agent.exe')
    )
    foreach ($p in $candidates) {
        if ($p -and (Test-Path -LiteralPath $p)) { return $p }
    }
    try {
        $proc = Get-Process -Name 'oink','oink-service','oink-agent' -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($proc -and $proc.Path) {
            $dir = Split-Path -Parent $proc.Path
            $cand = Join-Path $dir 'oink-agent.exe'
            if (Test-Path -LiteralPath $cand) { return $cand }
        }
    } catch {}
    return $null
}

function Get-CatalogProfiles([string]$profilesDir) {
    if (-not (Test-Path -LiteralPath $profilesDir)) { return @() }
    $f = Get-ChildItem -Path $profilesDir -Filter "*.json" -ErrorAction SilentlyContinue |
         Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
    if (-not $f) { return @() }
    try {
        $json = Get-Content -Path $f.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($json.catalog_cbor) {
            return [OinkDdcHelper]::ListProfiles($json.catalog_cbor)
        }
    } catch {}
    return @()
}

function Extract-MonitorToken([string]$deviceId) {
    if ([string]::IsNullOrWhiteSpace($deviceId)) { return "" }
    $parts = $deviceId.Split('\')
    if ($parts.Length -ge 2 -and -not [string]::IsNullOrWhiteSpace($parts[1])) {
        return $parts[1]
    }
    return $deviceId
}

function Read-Prompt([string]$label, [string]$defaultValue) {
    $promptText = if ([string]::IsNullOrEmpty($defaultValue)) { $label } else { "$label [$defaultValue]" }
    $ans = Read-Host $promptText
    if ([string]::IsNullOrWhiteSpace($ans)) { return $defaultValue }
    return $ans.Trim()
}

function Save-ConfigUtf8NoBom([string]$path, [hashtable]$cfg) {
    $dir = Split-Path -Parent $path
    if ($dir -and -not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
    $json = ($cfg | ConvertTo-Json -Depth 6) + "`n"
    $enc = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($path, $json, $enc)
}

function Load-Config([string]$path) {
    $raw = Get-Content -LiteralPath $path -Raw -Encoding UTF8
    $cfg = $raw | ConvertFrom-Json
    return $cfg
}

function Test-ConfigObject($cfg) {
    $errors = New-Object System.Collections.Generic.List[string]
    if (-not $cfg.layouts -or [string]::IsNullOrWhiteSpace($cfg.layouts.mac)) {
        $errors.Add("layouts.mac must be a non-empty string")
    }
    if (-not $cfg.layouts -or [string]::IsNullOrWhiteSpace($cfg.layouts.windows)) {
        $errors.Add("layouts.windows must be a non-empty string")
    }
    if ($cfg.layouts -and $cfg.layouts.mac -and $cfg.layouts.windows -and ($cfg.layouts.mac -eq $cfg.layouts.windows)) {
        $errors.Add("layouts.mac and layouts.windows must be different")
    }
    try {
        $m = [int]$cfg.inputs.mac
        $w = [int]$cfg.inputs.windows
        if ($m -le 0 -or $w -le 0) {
            $errors.Add("inputs.mac and inputs.windows must be positive integers")
        } elseif ($m -eq $w) {
            $errors.Add("inputs.mac and inputs.windows must be different")
        }
    } catch {
        $errors.Add("inputs.mac and inputs.windows must be integers")
    }
    return $errors
}

function Invoke-Detect([string]$profilesDir, [string]$configuredAgent) {
    Write-Output "=== oink-ddc-sync v$ScriptVersion environment detection (Windows) ==="
    Write-Output ""
    $agent = Find-OinkAgentExe $configuredAgent
    Write-Output ("oink-agent : " + $(if ($agent) { $agent } else { "NOT FOUND (optional; cursor centering still works locally)" }))
    Write-Output "profiles   : $profilesDir"
    Write-Output ""

    Write-Output "[1] Connected monitors (Win32 / dxva2 DDC/CI):"
    $monitors = [OinkDdcHelper]::ListMonitors()
    if ($monitors.Count -eq 0) {
        Write-Output "  (no monitors detected)"
    } else {
        foreach ($m in $monitors) {
            $prim = if ($m.IsPrimary) { " [PRIMARY]" } else { "" }
            $inStr = if ($m.CurrentInput -ge 0) { "$($m.CurrentInput)" } else { "unreadable" }
            $token = Extract-MonitorToken $m.DeviceId
            Write-Output ("  {0}. {1}{2} | {3} | current VCP 0x60: {4}" -f $m.Index, $m.DeviceId, $prim, $m.Bounds, $inStr)
            Write-Output ("     desc={0} | suggested monitor_match={1}" -f $m.PhysicalDescription, $token)
        }
    }

    Write-Output ""
    Write-Output "[2] Oink layout profiles:"
    $profiles = Get-CatalogProfiles $profilesDir
    if ($profiles.Count -eq 0) {
        Write-Output "  (no Oink layout profiles found in $profilesDir)"
    } else {
        $i = 0
        foreach ($p in $profiles) {
            $i++
            $mark = if ($p.IsActive) { " *ACTIVE*" } else { "" }
            Write-Output ("  {0}. {1}{2}" -f $i, $p.Name, $mark)
        }
    }

    Write-Output ""
    Write-Output "[3] Reference DDC/CI input codes:"
    Show-CommonInputs
}

function Invoke-Init([string]$targetPath) {
    $profilesDir = Get-DefaultProfilesDir
    Write-Output "=== oink-ddc-sync v$ScriptVersion interactive setup (Windows) ==="
    Write-Output ""

    $monitors = [OinkDdcHelper]::ListMonitors()
    $suggestedMatch = ""
    $detectedWinInput = ""
    if ($monitors.Count -gt 0) {
        Write-Output "Detected monitors:"
        foreach ($m in $monitors) {
            $prim = if ($m.IsPrimary) { " [PRIMARY]" } else { "" }
            $inStr = if ($m.CurrentInput -ge 0) { "$($m.CurrentInput)" } else { "unreadable" }
            Write-Output ("  {0}. {1}{2} | {3} | current input={4}" -f $m.Index, $m.DeviceId, $prim, $m.Bounds, $inStr)
        }
        $choice = Read-Prompt "Select shared monitor number, enter a custom monitor_match substring, or leave blank for auto" "1"
        $num = 0
        if ([int]::TryParse($choice, [ref]$num) -and $num -ge 1 -and $num -le $monitors.Count) {
            $picked = $monitors[$num - 1]
            $suggestedMatch = Extract-MonitorToken $picked.DeviceId
            if ($picked.CurrentInput -gt 0) {
                $detectedWinInput = "$($picked.CurrentInput)"
            }
        } else {
            $suggestedMatch = $choice
        }
    } else {
        $suggestedMatch = Read-Prompt "Enter windows.monitor_match substring (or leave blank for auto)" ""
    }

    Write-Output ""
    $profiles = Get-CatalogProfiles $profilesDir
    if ($profiles.Count -gt 0) {
        Write-Output "Detected Oink layout profiles:"
        $i = 0
        foreach ($p in $profiles) {
            $i++
            $mark = if ($p.IsActive) { " *ACTIVE*" } else { "" }
            Write-Output ("  {0}. {1}{2}" -f $i, $p.Name, $mark)
        }
        Write-Output "Enter either the number above or the exact layout name."
    }

    function Pick-Layout([string]$promptLabel, [string]$fallback) {
        $ans = Read-Prompt $promptLabel $fallback
        $n = 0
        if ($profiles.Count -gt 0 -and [int]::TryParse($ans, [ref]$n) -and $n -ge 1 -and $n -le $profiles.Count) {
            return $profiles[$n - 1].Name
        }
        return $ans
    }

    $macLayout = Pick-Layout "Oink layout name when shared monitor shows Mac" "Shared-Mac"
    $winLayout = Pick-Layout "Oink layout name when shared monitor shows Windows" "Shared-Win"

    Write-Output ""
    Show-CommonInputs
    $winInDefault = if ($detectedWinInput) { $detectedWinInput } else { "15" }
    $macInDefault = if ($winInDefault -ne "16") { "16" } else { "15" }
    $winInput = [int](Read-Prompt "DDC input code for Windows port" $winInDefault)
    $macInput = [int](Read-Prompt "DDC input code for Mac port" $macInDefault)
    $centerAns = Read-Prompt "Silently center cursor on shared display when switching to Windows? (y/n)" "y"

    $cfg = @{
        layouts = @{
            mac = $macLayout
            windows = $winLayout
            fallback_profile_ids = @{
                mac = ""
                windows = ""
            }
        }
        inputs = @{
            mac = $macInput
            windows = $winInput
            control = "input"
        }
        macos = @{
            display_selector = ""
            m1ddc_path = ""
            oink_agent_path = "/Applications/Oink.app/Contents/MacOS/oink-agent"
            oink_profiles_dir = "~/Library/Application Support/Oink/layout-profiles-v2"
            log_path = "~/Library/Logs/oink-ddc-sync.log"
            enable_reverse_sync = $true
            center_cursor = $true
            center_min_display_width = 2000
            single_side_ddc = $true
            read_wait_ms = 0
        }
        windows = @{
            monitor_match = $suggestedMatch
            oink_agent_path = ""
            oink_profiles_dir = ""
            log_path = ""
            center_cursor = $centerAns.ToLower().StartsWith("y")
            single_side_ddc = $true
        }
        timing = @{
            poll_interval_sec = 0.15
            ddc_probe_interval_sec = 1.5
            ddc_debounce_count = 2
            cooldown_after_oink_switch_sec = 6.0
            cooldown_after_monitor_switch_sec = 5.0
            cursor_recall_delay_sec = 0.25
            cursor_warp_delay_sec = 0.10
        }
    }

    Save-ConfigUtf8NoBom -path $targetPath -cfg $cfg
    Write-Output ""
    Write-Output "Saved config to: $targetPath"
}

# ---------------------------------------------------------------------------
# Entrypoint dispatch
# ---------------------------------------------------------------------------

if ($Init) {
    $target = if ([string]::IsNullOrWhiteSpace($ConfigPath)) {
        Join-Path $env:LOCALAPPDATA "oink-ddc-sync\config.json"
    } else {
        $ConfigPath
    }
    Invoke-Init $target
    exit 0
}

$resolvedConfig = Resolve-ConfigPath $ConfigPath

if ($Detect) {
    $profilesDir = Get-DefaultProfilesDir
    $agentCfg = ""
    if ($resolvedConfig) {
        try {
            $tmpCfg = Load-Config $resolvedConfig
            if ($tmpCfg.windows.oink_profiles_dir) { $profilesDir = $tmpCfg.windows.oink_profiles_dir }
            if ($tmpCfg.windows.oink_agent_path) { $agentCfg = $tmpCfg.windows.oink_agent_path }
        } catch {}
    }
    Invoke-Detect $profilesDir $agentCfg
    exit 0
}

if ($SwitchNow -gt 0) {
    $matchVal = $MonitorMatch
    $expectedWin = 0
    if ($resolvedConfig) {
        try {
            $tmpCfg = Load-Config $resolvedConfig
            if ([string]::IsNullOrWhiteSpace($matchVal) -and $tmpCfg.windows.monitor_match) {
                $matchVal = [string]$tmpCfg.windows.monitor_match
            }
            if ($tmpCfg.inputs.windows) {
                $expectedWin = [uint32]$tmpCfg.inputs.windows
            }
        } catch {}
    }
    $res = [OinkDdcHelper]::SwitchInput([uint32]$SwitchNow, $matchVal, [uint32]$expectedWin)
    Write-Output "[$(Get-Date -Format 'HH:mm:ss')] SwitchNow=$SwitchNow -> $res"
    exit 0
}

if (-not $resolvedConfig) {
    Write-Error "config.json not found. Run with -Init to create one, or pass -ConfigPath <path>."
    exit 1
}

$cfg = Load-Config $resolvedConfig
$cfgErrors = Test-ConfigObject $cfg
if ($cfgErrors.Count -gt 0) {
    Write-Error ("Invalid config ($resolvedConfig): " + ($cfgErrors -join "; "))
    exit 1
}

$layoutMac = [string]$cfg.layouts.mac
$layoutWin = [string]$cfg.layouts.windows
$macInput = [uint32]$cfg.inputs.mac
$winInput = [uint32]$cfg.inputs.windows

$winCfg = $cfg.windows
$timingCfg = $cfg.timing

$effectiveMonitorMatch = if (-not [string]::IsNullOrWhiteSpace($MonitorMatch)) {
    $MonitorMatch
} elseif ($winCfg -and $winCfg.monitor_match) {
    [string]$winCfg.monitor_match
} else {
    ""
}

$oinkDir = if ($winCfg -and -not [string]::IsNullOrWhiteSpace($winCfg.oink_profiles_dir)) {
    [Environment]::ExpandEnvironmentVariables([string]$winCfg.oink_profiles_dir)
} else {
    Get-DefaultProfilesDir
}

$logFile = if ($winCfg -and -not [string]::IsNullOrWhiteSpace($winCfg.log_path)) {
    [Environment]::ExpandEnvironmentVariables([string]$winCfg.log_path)
} else {
    Get-DefaultLogPath
}

$configuredAgent = if ($winCfg -and $winCfg.oink_agent_path) { [string]$winCfg.oink_agent_path } else { "" }
$enableCenter = if ($winCfg -and $null -ne $winCfg.center_cursor) { [bool]$winCfg.center_cursor } else { $true }
$singleSideDdc = if ($winCfg -and $null -ne $winCfg.single_side_ddc) { [bool]$winCfg.single_side_ddc } else { $true }

$pollMs = if ($timingCfg -and $timingCfg.poll_interval_sec) { [int]([double]$timingCfg.poll_interval_sec * 1000) } else { 150 }
if ($pollMs -lt 50) { $pollMs = 50 }
$recallDelayMs = if ($timingCfg -and $null -ne $timingCfg.cursor_recall_delay_sec) { [int]([double]$timingCfg.cursor_recall_delay_sec * 1000) } else { 250 }
$warpDelayMs = if ($timingCfg -and $null -ne $timingCfg.cursor_warp_delay_sec) { [int]([double]$timingCfg.cursor_warp_delay_sec * 1000) } else { 100 }

if ($Validate) {
    Write-Output "OK: $resolvedConfig is valid."
    Write-Output "  layouts       : mac='$layoutMac', windows='$layoutWin'"
    Write-Output "  inputs        : mac=$macInput, windows=$winInput"
    Write-Output "  monitor_match : $(if ($effectiveMonitorMatch) { $effectiveMonitorMatch } else { '(auto)' })"
    Write-Output "  single_side   : $singleSideDdc"
    exit 0
}

$ErrorActionPreference = "SilentlyContinue"

$logDir = Split-Path -Parent $logFile
if ($logDir -and -not (Test-Path -LiteralPath $logDir)) {
    New-Item -ItemType Directory -Path $logDir -Force | Out-Null
}

function Write-Log($msg) {
    $line = "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $msg"
    Write-Output $line
    Add-Content -Path $logFile -Value $line -Encoding UTF8
}

function Get-ActiveLayout {
    $f = Get-ChildItem -Path $oinkDir -Filter "*.json" | Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
    if (-not $f) { return $null }
    try {
        $json = Get-Content -Path $f.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($json.catalog_cbor) {
            return [OinkDdcHelper]::ReadActiveProfileName($json.catalog_cbor)
        }
    } catch {}
    return $null
}

function Center-SharedDisplay {
    if (-not $enableCenter) { return }
    if ($recallDelayMs -gt 0) { Start-Sleep -Milliseconds $recallDelayMs }
    $agent = Find-OinkAgentExe $configuredAgent
    if ($agent) {
        try {
            & $agent return-pointer-home 2>&1 | Out-Null
            Write-Log "oink-agent return-pointer-home ok ($agent)"
        } catch {
            Write-Log "oink-agent return-pointer-home warning: $_"
        }
    } else {
        Write-Log "oink-agent.exe not found; centering local cursor only"
    }
    if ($warpDelayMs -gt 0) { Start-Sleep -Milliseconds $warpDelayMs }
    $cres = [OinkDdcHelper]::CenterCursorOnMonitor($effectiveMonitorMatch)
    Write-Log "cursor -> Windows shared display: $cres"
}

$lastStamp = ""
$lastProfile = Get-ActiveLayout
Write-Log "oink-ddc-sync v$ScriptVersion (Windows, single_side_ddc=$singleSideDdc) started; config=$resolvedConfig dir=$oinkDir initial_layout=$lastProfile"

while ($true) {
    $f = Get-ChildItem -Path $oinkDir -Filter "*.json" | Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
    if ($f) {
        $stamp = "$($f.FullName)|$($f.LastWriteTimeUtc.Ticks)|$($f.Length)"
        if ($stamp -ne $lastStamp) {
            $lastStamp = $stamp
            $prof = Get-ActiveLayout
            if ($prof -and $prof -ne $lastProfile) {
                Write-Log "layout changed: $lastProfile -> $prof"
                $lastProfile = $prof
                if ($prof -eq $layoutMac) {
                    $res = [OinkDdcHelper]::SwitchInput($macInput, $effectiveMonitorMatch, $winInput)
                    Write-Log "DDC -> Mac($macInput): $res"
                } elseif ($prof -eq $layoutWin) {
                    if ($singleSideDdc) {
                        Write-Log "layout='$layoutWin': skipping Win-side DDC write (single-side mode: macOS handles Mac->Win)"
                    } else {
                        $res = [OinkDdcHelper]::SwitchInput($winInput, $effectiveMonitorMatch, $macInput)
                        Write-Log "DDC -> Win($winInput): $res"
                    }
                    Center-SharedDisplay
                }
            }
        }
    }
    Start-Sleep -Milliseconds $pollMs
}
