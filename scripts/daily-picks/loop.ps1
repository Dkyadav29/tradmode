# Run the daily picks repeatedly through the trading day, then once more after the close.
#   powershell -ExecutionPolicy Bypass -File scripts\daily-picks\loop.ps1 [-EveryMinutes 30] [-Until 15:30] [-Final 16:20]
# Intraday snapshots: reports\daily-picks\intraday\TrdoMode-Picks-<date>-<HHmm>.xlsx
# Final (after close):  reports\daily-picks\TrdoMode-Daily-Picks-<date>.xlsx
param([int]$EveryMinutes = 30, [string]$Until = '15:30', [string]$Final = '16:20')
$ErrorActionPreference = 'Continue'
$root = Resolve-Path (Join-Path $PSScriptRoot '..\..')
$dir = Join-Path $root 'reports\daily-picks'
$snap = Join-Path $dir 'intraday'
New-Item -ItemType Directory -Force $snap | Out-Null
$today = Get-Date -Format 'yyyy-MM-dd'
$untilAt = [datetime]::ParseExact("$today $Until", 'yyyy-MM-dd HH:mm', $null)
$finalAt = [datetime]::ParseExact("$today $Final", 'yyyy-MM-dd HH:mm', $null)

function Invoke-Picks([string]$label) {
    $t = Get-Date
    Write-Host "=== $label run at $($t.ToString('HH:mm')) ==="
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'run.ps1')
    $ok = $LASTEXITCODE -eq 0
    Write-Host "=== $label run finished at $((Get-Date).ToString('HH:mm')) ok=$ok ==="
    return $ok
}

while ((Get-Date) -lt $untilAt) {
    $start = Get-Date
    if (Invoke-Picks 'Intraday') {
        $f = Get-ChildItem $dir -Filter "TrdoMode-Daily-Picks-*.xlsx" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
        if ($f) { Copy-Item $f.FullName (Join-Path $snap ("TrdoMode-Picks-$today-" + $start.ToString('HHmm') + '.xlsx')) -Force }
    }
    $next = $start.AddMinutes($EveryMinutes)
    if ($next -ge $untilAt) { break }
    $wait = ($next - (Get-Date)).TotalSeconds
    if ($wait -gt 0) { Start-Sleep -Seconds ([int]$wait) }
}

$wait = ($finalAt - (Get-Date)).TotalSeconds
if ($wait -gt 0) { Write-Host "Waiting for the close data until $Final..."; Start-Sleep -Seconds ([int]$wait) }
$env:PICKS_FULL = '1'  # final file: recompute every model's past accuracy on the closing prices
Invoke-Picks 'Final (after close)' | Out-Null
Write-Host "Done. Final file: $(Join-Path $dir "TrdoMode-Daily-Picks-$today.xlsx")"
