<#
.SYNOPSIS
  Forecast vs actual, day after day: what Quant Lab said the evening before against what the price did the next day,
  for a range of sessions, as one Excel (summary by day, all rows, one sheet per day, by stock) plus a CSV.

.DESCRIPTION
  Wraps  backend\manage.py forecast_vs_actual.  Uses stored data only (no download), so it runs any time, market open or closed.
  Default range: from the first stored forecast to the last completed session. Output: reports\forecast-vs-actual\.

.PARAMETER From    First session, yyyy-MM-dd.
.PARAMETER To      Last session, yyyy-MM-dd.
.PARAMETER Calls   Only these calls, e.g. BUY or BUY,AVOID. Default: all (BUY, WAIT, AVOID).
.PARAMETER Open    Open the Excel when done.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\forecast-vs-actual\run.ps1
  powershell -ExecutionPolicy Bypass -File scripts\forecast-vs-actual\run.ps1 -From 2026-12-01 -To 2026-12-31 -Calls BUY -Open
#>
param(
    [string]$From,
    [string]$To,
    [string]$Calls,
    [switch]$Open,
    [string]$Market = 'IN'
)
$ErrorActionPreference = 'Continue'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$backend = Join-Path $root 'backend'
$py = Join-Path $backend '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { Write-Error "Python venv not found at $py (use backend\.venv)"; exit 1 }

$cmdArgs = @('manage.py', 'forecast_vs_actual', '--market', $Market)
if ($From) { $cmdArgs += @('--from', $From) }
if ($To) { $cmdArgs += @('--to', $To) }
if ($Calls) { $cmdArgs += @('--calls', $Calls) }

Push-Location $backend
try {
    & $py @cmdArgs | Tee-Object -Variable out | Out-Host
    $code = $LASTEXITCODE
} finally { Pop-Location }

if ($Open -and $code -eq 0) {
    $line = ($out | Where-Object { $_ -like 'Written:*' } | Select-Object -Last 1)
    if ($line -match 'Written:\s+(.+?\.xlsx)') { Start-Process $Matches[1] }
}
exit $code
