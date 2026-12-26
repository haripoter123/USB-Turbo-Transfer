param(
    [Parameter(Mandatory = $true)][string]$Device,
    [Parameter(Mandatory = $true)][string]$Source,
    [string]$Output = 'benchmark-results',
    [int]$BufferSize = 0,
    [switch]$VerifySha256
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$sourcePath = (Resolve-Path -LiteralPath $Source -ErrorAction Stop).Path
if (-not (Test-Path -LiteralPath $sourcePath -PathType Container)) {
    throw "Benchmark source must be an existing dataset folder: $sourcePath"
}
if (-not (Test-Path $python)) { throw 'Project Python environment is missing. Run setup.ps1 first.' }
$env:PYTHONPATH = Join-Path $root 'src\python'
$script = Join-Path $PSScriptRoot 'benchmark_transfer.py'
$arguments = @($script, '--device', $Device, '--source', $sourcePath, '--output', $Output)
if ($BufferSize -gt 0) { $arguments += @('--buffer-size', [string]$BufferSize) }
if ($VerifySha256) { $arguments += '--verify-sha256' }
& $python @arguments
if ($LASTEXITCODE -ne 0) { throw "Benchmark failed (exit $LASTEXITCODE)." }
