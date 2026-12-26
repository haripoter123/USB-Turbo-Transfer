param([switch]$SkipInstall)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$venv = Join-Path $root '.venv'
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { throw 'Python 3.11 is required. Install the official x64 Python 3.11 release first.' }
$versionText = & $python.Source --version 2>&1
if ($versionText -notmatch 'Python 3\.11(?:\.|$)') { throw "Python 3.11 is required; found $versionText" }
$pointerBits = & $python.Source -c 'import struct; print(struct.calcsize(''P'') * 8)'
if ($LASTEXITCODE -ne 0 -or "$pointerBits".Trim() -ne '64') {
  throw "64-bit Python 3.11 is required; found a $(("$pointerBits").Trim())-bit interpreter."
}
if (-not (Test-Path (Join-Path $venv 'Scripts\python.exe'))) {
  & $python.Source -m venv $venv
  if ($LASTEXITCODE -ne 0) { throw "Failed to create the project virtual environment (exit $LASTEXITCODE)." }
}
if (-not $SkipInstall) {
  & (Join-Path $venv 'Scripts\python.exe') -m pip install -r (Join-Path $root 'requirements.lock.txt')
  if ($LASTEXITCODE -ne 0) { throw "Python dependency installation failed (exit $LASTEXITCODE)." }
}
Write-Host 'Project Python environment is ready.'
