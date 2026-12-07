<#
.SYNOPSIS
  TrdoMode live picks tracker: which stocks the system said to BUY today, at what prices, whether each price was
  reached, and if not, why (from the tape). Run any time during the session; after the close it shows the final picture.

.DESCRIPTION
  Wraps  backend\manage.py track_live_picks  (see that file for the method). Sources: the next-session BUY plans
  (Quant Lab -> Next session, made from the previous close for the whole universe) and the AI daily picks made before
  the open. Live prices: Yahoo Finance, one request per tracked symbol (about 40), so it is safe to run every few minutes.
  Nothing here changes stored data or places orders.

.PARAMETER Loop             Keep running every -IntervalMinutes until the market closes (15:30 IST) or Ctrl+C.
.PARAMETER IntervalMinutes  Minutes between runs in loop mode. Default 5.
.PARAMETER Date             Session to track (yyyy-MM-dd). Default: today.
.PARAMETER Symbols          Only these stocks.
.PARAMETER NoAi             Skip the AI swing picks table.
.PARAMETER Quiet            Summary lines only (no table) on the console; the files are still written.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\live-tracker\run.ps1
  powershell -ExecutionPolicy Bypass -File scripts\live-tracker\run.ps1 -Loop -IntervalMinutes 5
  powershell -ExecutionPolicy Bypass -File scripts\live-tracker\run.ps1 -Date 2026-12-04

.OUTPUTS
  reports\live-tracker\<date>\latest.md, latest.csv, latest.json, live-picks-<HHMM>.json (one per run),
  TrdoMode-Live-Picks-<date>.xlsx (sheets: BUY plans today, AI swing picks, Read me).
#>
param(
    [switch]$Loop,
    [int]$IntervalMinutes = 5,
    [string]$Date,
    [string[]]$Symbols,
    [switch]$NoAi,
    [switch]$Quiet,
    [string]$Market = 'IN'
)
$ErrorActionPreference = 'Continue'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$backend = Join-Path $root 'backend'
$py = Join-Path $backend '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { Write-Error "Python venv not found at $py (use backend\.venv)"; exit 1 }

$cmdArgs = @('manage.py', 'track_live_picks', '--market', $Market)
if ($Date) { $cmdArgs += @('--date', $Date) }
if ($Symbols) { $cmdArgs += '--symbols'; $cmdArgs += $Symbols }
if ($NoAi) { $cmdArgs += '--no-ai' }
if ($Quiet) { $cmdArgs += '--quiet' }

$script:code = 0
function Invoke-Tracker {
    # Output goes straight to the console (Out-Host), so nothing is captured into a variable by the caller.
    Push-Location $backend
    try {
        Write-Host ("`n=== Live picks tracker  {0} ===" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')) -ForegroundColor Cyan
        & $py @cmdArgs | Out-Host
        $script:code = $LASTEXITCODE
    } finally { Pop-Location }
}

Invoke-Tracker
if (-not $Loop) { exit $script:code }

# Loop mode: repeat until the regular session has closed (15:30 IST plus one final run) or the user stops it.
$ist = [System.TimeZoneInfo]::FindSystemTimeZoneById('India Standard Time')
while ($true) {
    $nowIst = [System.TimeZoneInfo]::ConvertTime((Get-Date), $ist)
    if ($nowIst.TimeOfDay -ge [timespan]'15:31') {
        Write-Host "Session closed; final run done. The nightly run writes the official outcome after 20:00." -ForegroundColor Green
        break
    }
    Write-Host ("Next run in {0} min (Ctrl+C to stop)..." -f $IntervalMinutes) -ForegroundColor DarkGray
    Start-Sleep -Seconds ($IntervalMinutes * 60)
    Invoke-Tracker
}
exit $script:code
