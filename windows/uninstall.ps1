param(
    [switch]$PurgeConfig
)

$ErrorActionPreference = "SilentlyContinue"

$dstDir = Join-Path $env:LOCALAPPDATA "oink-ddc-sync"
$dstScript = Join-Path $dstDir "oink-ddc-sync.ps1"
$startupVbs = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup\oink-ddc-sync.vbs"

Get-CimInstance Win32_Process |
    Where-Object { $_.CommandLine -like "*oink-ddc-sync.ps1*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

if (Test-Path -LiteralPath $startupVbs) {
    Remove-Item -LiteralPath $startupVbs -Force
    Write-Output "[OK] Removed $startupVbs"
}

if ($PurgeConfig) {
    if (Test-Path -LiteralPath $dstDir) {
        Remove-Item -LiteralPath $dstDir -Recurse -Force
        Write-Output "[OK] Removed $dstDir"
    }
} else {
    if (Test-Path -LiteralPath $dstScript) {
        Remove-Item -LiteralPath $dstScript -Force
        Write-Output "[OK] Removed $dstScript"
    }
    Write-Output "[INFO] Kept config directory ($dstDir). Pass -PurgeConfig to remove it."
}

Write-Output "[OK] oink-ddc-sync uninstalled from Windows."
