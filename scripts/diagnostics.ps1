param()
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'

Write-Host 'USB Turbo Transfer environment diagnostics'
Write-Host "OS: $([Environment]::OSVersion.VersionString)"
Write-Host "OS architecture: $(if ([Environment]::Is64BitOperatingSystem) { 'x64' } else { 'x86' })"
Write-Host "Project: $root"

$pnputil = Get-Command pnputil.exe -ErrorAction SilentlyContinue
if ($pnputil) {
    Write-Host "`nConnected Windows Portable Devices:"
    & $pnputil.Source /enum-devices /class WPD /connected
    if ($LASTEXITCODE -ne 0) { Write-Warning "pnputil exited with code $LASTEXITCODE" }
} else {
    Write-Warning 'pnputil.exe was not found; skipping the PnP listing.'
}

Write-Host "`nRecent WPD/MTP driver events (last 24 hours):"
$since = (Get-Date).AddHours(-24)
try {
    $mtpEvents = Get-WinEvent -FilterHashtable @{
        LogName = 'Microsoft-Windows-WPD-MTPClassDriver/Operational'
        StartTime = $since
    } -MaxEvents 100 -ErrorAction Stop | Where-Object { $_.Id -in 1006, 1007, 1008 }
    if ($mtpEvents) {
        $mtpEvents | Select-Object TimeCreated, Id, LevelDisplayName, Message | Format-List
    } else {
        Write-Host 'No MTP startup or timeout events were recorded.'
    }
} catch {
    Write-Host "WPD-MTP Operational log unavailable: $($_.Exception.Message)"
}
try {
    $umdfEvents = Get-WinEvent -FilterHashtable @{
        LogName = 'System'
        Id = 10116
        StartTime = $since
    } -MaxEvents 50 -ErrorAction Stop | Where-Object { $_.Message -match 'POCO C75' }
    if ($umdfEvents) {
        $umdfEvents | Select-Object TimeCreated, Id, LevelDisplayName, Message | Format-List
    }
} catch {
    Write-Host "UMDF System events unavailable: $($_.Exception.Message)"
}
try {
    $werEvents = Get-WinEvent -FilterHashtable @{
        LogName = 'Application'
        Id = 1001
        StartTime = $since
    } -MaxEvents 100 -ErrorAction Stop | Where-Object {
        $_.Message -match 'WUDFHostProblem' -and $_.Message -match 'VID_2717.*PID_FF48'
    }
    if ($werEvents) {
        $werEvents | Select-Object TimeCreated, Id, ProviderName, Message | Format-List
    }
} catch {
    Write-Host "Windows Error Reporting events unavailable: $($_.Exception.Message)"
}

if (-not (Test-Path $python)) { throw 'Project Python environment is missing. Run setup.ps1 first.' }
$backend = Get-ChildItem (Join-Path $root 'src\python\usb_turbo') -Filter '_wpd_backend*.pyd' -ErrorAction SilentlyContinue
if (-not $backend) { throw 'Native WPD backend is not built. Build the project before running diagnostics.' }

$env:PYTHONPATH = Join-Path $root 'src\python'
@'
from usb_turbo.native import require_backend
devices = require_backend().enumerate_devices()
print("\nWPD application enumeration:")
for index, (device_id, name) in enumerate(devices, 1):
    print(f"{index}. {name or 'Portable device'} - {device_id}")
if not devices:
    print("No WPD devices were enumerated.")
'@ | & $python -
if ($LASTEXITCODE -ne 0) { throw "WPD enumeration failed (exit $LASTEXITCODE)." }
Write-Host "`nThis script only enumerates devices; it does not open storage or create/delete files."
