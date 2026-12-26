param([switch]$SkipPyInstallerInstall)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw 'Run setup.ps1 first to create the project Python environment.' }
$backend = Get-ChildItem (Join-Path $root 'src\python\usb_turbo') -Filter '_wpd_backend*.pyd' -File | Select-Object -First 1
if (-not $backend) { throw 'The native WPD module is missing. Build it with build.bat from an x64 Visual Studio developer prompt first.' }

& $python -m PyInstaller --version 2>$null
if ($LASTEXITCODE -ne 0) {
  if ($SkipPyInstallerInstall) { throw 'PyInstaller is not installed. Install PyInstaller 6.22.3 or omit -SkipPyInstallerInstall.' }
  & $python -m pip install 'PyInstaller==6.22.3'
  if ($LASTEXITCODE -ne 0) { throw "PyInstaller installation failed (exit $LASTEXITCODE)." }
}

Push-Location $root
try {
  $arguments = @(
    '-m', 'PyInstaller', '--noconfirm', '--clean', '--onefile', '--console',
    '--name', 'USB-Turbo-Transfer', '--distpath', 'dist', '--workpath', 'build\pyinstaller',
    '--paths', 'src\python', '--hidden-import', 'usb_turbo._wpd_backend',
    '--add-data', 'scripts;scripts', '--add-data', 'src\python;src\python',
    'scripts\launch_app.py'
  )
  & $python @arguments
  if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed (exit $LASTEXITCODE)." }
  $distribution = Join-Path $root 'dist'
  Copy-Item README.md, LICENSE, THIRD_PARTY_NOTICES.md, docs\GUIDE_RU.md -Destination $distribution -Force
  New-Item -ItemType Directory -Path (Join-Path $distribution 'docs') -Force | Out-Null
  Copy-Item (Join-Path $root 'docs\BUILD.md'), (Join-Path $root 'docs\TROUBLESHOOTING.md') `
    -Destination (Join-Path $distribution 'docs') -Force
  Write-Host "Executable: $(Join-Path $distribution 'USB-Turbo-Transfer.exe')"
}
finally {
  Pop-Location
}

