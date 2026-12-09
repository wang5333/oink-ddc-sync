param(
    [string]$ConfigPath = "",
    [switch]$NoStart
)

$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $PSCommandPath
$repoRoot = Split-Path -Parent $scriptDir
$srcScript = Join-Path $scriptDir "oink-ddc-sync.ps1"

$dstDir = Join-Path $env:LOCALAPPDATA "oink-ddc-sync"
$dstScript = Join-Path $dstDir "oink-ddc-sync.ps1"
$dstConfig = Join-Path $dstDir "config.json"
$startupVbs = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup\oink-ddc-sync.vbs"

if (-not (Test-Path -LiteralPath $srcScript)) {
    Write-Error "oink-ddc-sync.ps1 not found next to install.ps1."
    exit 1
}

if (-not (Test-Path -LiteralPath $dstDir)) {
    New-Item -ItemType Directory -Path $dstDir -Force | Out-Null
}

Copy-Item -LiteralPath $srcScript -Destination $dstScript -Force
Write-Output "[OK] Installed daemon script -> $dstScript"

if (-not [string]::IsNullOrWhiteSpace($ConfigPath)) {
    Copy-Item -LiteralPath $ConfigPath -Destination $dstConfig -Force
    Write-Output "[OK] Copied config -> $dstConfig"
} elseif (-not (Test-Path -LiteralPath $dstConfig)) {
    $repoConfig = Join-Path $repoRoot "config.json"
    if (Test-Path -LiteralPath $repoConfig) {
        Copy-Item -LiteralPath $repoConfig -Destination $dstConfig -Force
        Write-Output "[OK] Copied $repoConfig -> $dstConfig"
    } else {
        Write-Output "[INFO] No config.json found yet; launching interactive setup wizard..."
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $dstScript -Init -ConfigPath $dstConfig
    }
} else {
    Write-Output "[OK] Keeping existing config -> $dstConfig"
}

& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $dstScript -Validate -ConfigPath $dstConfig
if ($LASTEXITCODE -ne 0) {
    Write-Error "Config validation failed."
    exit 1
}

# Stop any running instance before restarting
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*oink-ddc-sync.ps1*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

$vbsLines = @(
    'Set sh = CreateObject("WScript.Shell")',
    ('sh.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""' + $dstScript + '"" -ConfigPath ""' + $dstConfig + '""", 0, False')
)
# Use UTF-16 LE so Windows Script Host handles non-ASCII Windows usernames cleanly
Set-Content -LiteralPath $startupVbs -Value $vbsLines -Encoding Unicode
Write-Output "[OK] Registered Startup launcher -> $startupVbs"

if ($NoStart) {
    Write-Output "[INFO] -NoStart set; skipping background launch."
    exit 0
}

Start-Process -FilePath "wscript.exe" -ArgumentList ('"' + $startupVbs + '"')
Write-Output "[OK] oink-ddc-sync started in background."
Write-Output "     Logs: $(Join-Path $dstDir 'oink-ddc-sync.log')"
