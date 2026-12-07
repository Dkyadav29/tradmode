<#
.SYNOPSIS
  TrdoMode nightly run: every module, every stock, one command.

.DESCRIPTION
  Runs the whole system after the close, in dependency order, and writes one report folder per night:

    0  Preflight        venv, database, is today a trading session, lock against a second copy
    1  Market data      EOD prices (ingest_history), 1-minute bars, fundamentals (<= 7 days old), news, NSE bhavcopy
                        reconciliation, data-quality scan, phantom-bar scan (report only)
    2  Daily picks      every AI model on every stock -> Excel (scripts\daily-picks\run.ps1), then record_predictions
                        and evaluate_predictions (AI Model Monitoring)
    3  Quant Lab        evaluate_decisions, forecast_next_session --universe all, decision-engine scan of the whole
                        universe (quant_scan.py), one research cycle (run_research), the ML lab studies (ml_study)
    4  Monitoring       score_baskets (every saved picks file vs NIFTY 50 and random baskets), paper_review
    5  Report           profit_frequency: per-stock profit frequency across every recorded call, + summary.md/json

  Every step is timed and logged; a failed step is recorded and the run continues with the next one.
  Nothing here places orders. Forecasts and predictions are append-only records: re-running a night is safe.

.PARAMETER ResearchBudget   Candidates for the research cycle (0 = skip). Default 60 (about 25 minutes).
.PARAMETER Studies          Comma-separated ML lab study kinds to run. Default: the fast eight.
.PARAMETER AllStudies       Also run deep, synthetic and rl (slow, one stock each).
.PARAMETER Force            Run the market-data downloads and the picks even on a non-trading day.
.PARAMETER No*              Skip a block (NoIngest, NoPicks, NoForecast, NoScan, NoResearch, NoStudies, NoMonitoring).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\nightly\run_all.ps1
  powershell -ExecutionPolicy Bypass -File scripts\nightly\run_all.ps1 -NoIngest -NoPicks -ResearchBudget 0   # quick: scoring + report only

.OUTPUTS
  reports\nightly\<date>\run.log, summary.md, summary.json, profit-frequency.csv, profit-frequency.json, profit-frequency.md
  plus the usual module reports: reports\daily-picks\, reports\daily-picks\quant\, reports\data-quality\, reports\paper-review\.
  Schedule it with scripts\nightly\register_task.ps1 (daily 20:00, task "TrdoMode nightly").
#>
param(
    [string]$Market = 'IN',
    [int]$ResearchBudget = 60,
    [string]$Studies = 'bayes,risk_factors,factors,models,portfolio,volatility,pairs_kalman,text',
    [switch]$AllStudies,
    [switch]$Force,
    [switch]$NoIngest,
    [switch]$NoPicks,
    [switch]$NoForecast,
    [switch]$NoScan,
    [switch]$NoResearch,
    [switch]$NoStudies,
    [switch]$NoMonitoring
)

$ErrorActionPreference = 'Continue'   # native commands write progress to stderr; only exit codes decide pass/fail
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$backend = Join-Path $root 'backend'
$py = Join-Path $backend '.venv\Scripts\python.exe'
$date = Get-Date -Format 'yyyy-MM-dd'
$out = Join-Path $root "reports\nightly\$date"
$lock = Join-Path $root 'reports\nightly\run.lock'
New-Item -ItemType Directory -Force $out | Out-Null
$runStart = Get-Date
$steps = New-Object System.Collections.ArrayList
$script:tradingDay = $true
$script:lastSession = ''

# ---------------------------------------------------------------------------------------------- helpers
function Add-Step([string]$Name, [string]$Status, [double]$Seconds, [string]$Note) {
    [void]$steps.Add([pscustomobject]@{ step = $Name; status = $Status; seconds = [math]::Round($Seconds, 1); note = $Note })
    $colour = 'Green'
    if ($Status -eq 'FAILED') { $colour = 'Red' } elseif ($Status -eq 'SKIPPED') { $colour = 'DarkGray' }
    Write-Host ("--- {0}: {1} ({2}s) {3}" -f $Name, $Status, [math]::Round($Seconds), $Note) -ForegroundColor $colour
}

function Invoke-Step {
    param([string]$Name, [scriptblock]$Body, [bool]$Skip = $false, [string]$SkipReason = '')
    if ($Skip) { Add-Step $Name 'SKIPPED' 0 $SkipReason; return }
    Write-Host ("`n=== {0}  {1} ===" -f $Name, (Get-Date -Format 'HH:mm:ss')) -ForegroundColor Cyan
    $t0 = Get-Date
    $status = 'OK'; $note = ''
    $global:LASTEXITCODE = 0
    try {
        & $Body
        if ($LASTEXITCODE -ne 0) { $status = 'FAILED'; $note = "exit code $LASTEXITCODE" }
    } catch {
        $status = 'FAILED'; $note = $_.Exception.Message
    }
    $global:LASTEXITCODE = 0
    Add-Step $Name $status ((Get-Date) - $t0).TotalSeconds $note
}

function Invoke-Manage {
    # Run a Django management command from backend\; throw on a non-zero exit so the step is marked FAILED.
    param([Parameter(ValueFromRemainingArguments = $true)][string[]]$CmdArgs)
    Push-Location $backend
    try {
        & $py manage.py @CmdArgs
        if ($LASTEXITCODE -ne 0) { throw "manage.py $($CmdArgs[0]) exited with code $LASTEXITCODE" }
    } finally { Pop-Location }
}

function Invoke-Shell([string]$Code) {
    # Run a Python snippet inside Django (manage.py shell -c) and return its stdout lines.
    Push-Location $backend
    try { return (& $py manage.py shell -c $Code 2>$null) } finally { Pop-Location }
}

# ---------------------------------------------------------------------------------------------- lock + log
if (Test-Path $lock) {
    $age = (Get-Date) - (Get-Item $lock).LastWriteTime
    if ($age.TotalHours -lt 12) {
        Write-Host "Another nightly run started $([math]::Round($age.TotalMinutes)) minutes ago (lock: $lock). Exiting." -ForegroundColor Yellow
        exit 2
    }
    Write-Host "Stale lock from $($age.TotalHours.ToString('0.0')) hours ago; taking over."
}
Set-Content -Path $lock -Value "$PID $(Get-Date -Format s)" -Encoding ascii
Start-Transcript -Path (Join-Path $out 'run.log') -Append | Out-Null

$exitCode = 0
try {
    Write-Host "TrdoMode nightly run  $date  market $Market  root $root"

    # ------------------------------------------------------------------------------------------ 0 preflight
    Invoke-Step 'Preflight (venv, database, calendar)' {
        if (-not (Test-Path $py)) { throw "Python venv not found at $py (see backend\README.md)" }
        $lines = Invoke-Shell @"
from django.db import connection
from apps.marketdata.calendar import is_trading_day, today_local
from apps.marketdata.models import DailyBar, Instrument
connection.ensure_connection()
today = today_local('$Market')
bench = Instrument.objects.filter(market='$Market', is_benchmark=True).first()
last = DailyBar.objects.filter(instrument=bench).order_by('-date').values_list('date', flat=True).first() if bench else None
print('DB_OK')
print('TRADING_DAY=' + ('YES' if is_trading_day(today, '$Market') else 'NO'))
print('LAST_SESSION=' + (last.isoformat() if last else 'none'))
"@
        if (-not ($lines -match '^DB_OK')) { throw 'Database not reachable (manage.py shell failed)' }
        $td = ($lines | Where-Object { $_ -like 'TRADING_DAY=*' } | Select-Object -First 1)
        $ls = ($lines | Where-Object { $_ -like 'LAST_SESSION=*' } | Select-Object -First 1)
        if ($td) { $script:tradingDay = ($td -eq 'TRADING_DAY=YES') }
        if ($ls) { $script:lastSession = ($ls -replace '^LAST_SESSION=', '') }
        Write-Host "Database OK. $td. Last stored benchmark session: $script:lastSession"
    }
    $downloads = $script:tradingDay -or $Force
    $skipWhy = 'not a trading day (use -Force to run anyway)'
    $noIngestWhy = if ($NoIngest) { '-NoIngest' } else { $skipWhy }

    # ------------------------------------------------------------------------------------------ 1 market data
    Invoke-Step 'EOD prices (ingest_history)' { Invoke-Manage ingest_history --workers 2 } -Skip:($NoIngest -or -not $downloads) -SkipReason $noIngestWhy
    Invoke-Step '1-minute bars (ingest_intraday)' { Invoke-Manage ingest_intraday --days 7 } -Skip:($NoIngest -or -not $downloads) -SkipReason $noIngestWhy
    Invoke-Step 'Fundamentals (ingest_fundamentals, <= 7 days old)' { Invoke-Manage ingest_fundamentals --market $Market --max-age-days 7 } -Skip:$NoIngest -SkipReason '-NoIngest'
    Invoke-Step 'News headlines (ingest_news)' { Invoke-Manage ingest_news --days 3 } -Skip:$NoIngest -SkipReason '-NoIngest'
    Invoke-Step 'NSE bhavcopy reconciliation (read-only)' { Invoke-Manage reconcile_bhavcopy } -Skip:($NoIngest -or -not $downloads) -SkipReason $noIngestWhy
    Invoke-Step 'Data-quality scan' { Invoke-Manage data_quality --market $Market }
    Invoke-Step 'Phantom-bar scan (dry run, report only)' { Invoke-Manage clean_phantom_bars --market $Market }

    # ------------------------------------------------------------------------------------------ 2 daily picks (all AI models, every stock)
    $picksJson = Join-Path $root 'reports\daily-picks\work\picks.json'
    $noPicksWhy = if ($NoPicks) { '-NoPicks' } else { $skipWhy }
    Invoke-Step 'Daily picks: every AI model on every stock -> Excel' {
        $env:PICKS_FULL = '1'; $env:PICKS_SKIP_INGEST = '1'; $env:PICKS_ONLY = '1'
        try {
            & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'scripts\daily-picks\run.ps1')
            if ($LASTEXITCODE -ne 0) { throw "run.ps1 exited with code $LASTEXITCODE" }
        } finally { Remove-Item Env:PICKS_FULL, Env:PICKS_SKIP_INGEST, Env:PICKS_ONLY -ErrorAction SilentlyContinue }
    } -Skip:($NoPicks -or -not $downloads) -SkipReason $noPicksWhy
    Invoke-Step 'Record AI predictions (record_predictions)' { Invoke-Manage record_predictions $picksJson } -Skip:($NoPicks -or -not $downloads -or -not (Test-Path $picksJson)) -SkipReason 'no picks file from this run'
    Invoke-Step 'Score AI predictions due (evaluate_predictions)' { Invoke-Manage evaluate_predictions }

    # ------------------------------------------------------------------------------------------ 3 Quant Lab
    Invoke-Step 'Score past quant decisions (evaluate_decisions)' { Invoke-Manage evaluate_decisions --market $Market }
    Invoke-Step 'Next-session forecast, full universe (forecast_next_session)' { Invoke-Manage forecast_next_session --market $Market --universe all } -Skip:$NoForecast -SkipReason '-NoForecast'
    # Self-learning memory: verify the plans published for today, learn from every verified plan, publish tomorrow's
    # entry / stop-loss / take-profit Excel (reports\tomorrow\) and append the journal (reports\tomorrow\memory.md).
    Invoke-Step 'Self-learning memory: verify today, learn, plan tomorrow (learn_and_predict)' { Invoke-Manage learn_and_predict --market $Market --quiet } -Skip:$NoForecast -SkipReason '-NoForecast'
    $noScanWhy = if ($NoScan) { '-NoScan' } else { $skipWhy }
    Invoke-Step 'Decision-engine scan of the whole universe (quant_scan.py)' {
        $env:QUANT_SCAN_OUT = Join-Path $root "reports\daily-picks\quant\quant-scan-$date.json"
        $env:QUANT_SCAN_MARKET = $Market
        $env:QUANT_SCAN_USER = 'none'   # default risk limits, no portfolio: what the engine says before any user's kill switch
        try {
            # Pass the arguments as one array: written inline, PowerShell binds `-c` to Invoke-Manage's own -CmdArgs parameter
            # (prefix match) and the step fails with "A positional parameter cannot be found that accepts argument 'shell'".
            Invoke-Manage -CmdArgs @('shell', '-c', "exec(open(r'..\scripts\daily-picks\quant_scan.py', encoding='utf-8').read())")
        } finally { Remove-Item Env:QUANT_SCAN_OUT, Env:QUANT_SCAN_MARKET, Env:QUANT_SCAN_USER -ErrorAction SilentlyContinue }
    } -Skip:($NoScan -or -not $downloads) -SkipReason $noScanWhy
    Invoke-Step "Research cycle, budget $ResearchBudget (run_research)" { Invoke-Manage run_research --market $Market --budget $ResearchBudget } -Skip:($NoResearch -or $ResearchBudget -le 0) -SkipReason 'research disabled'
    $kinds = @()
    if (-not $NoStudies -and $Studies) { $kinds = @($Studies.Split(',') | ForEach-Object { $_.Trim() } | Where-Object { $_ }) }
    if (-not $NoStudies -and $AllStudies) { $kinds = @($kinds + @('deep', 'synthetic', 'rl') | Select-Object -Unique) }
    foreach ($k in $kinds) {
        Invoke-Step "ML lab study: $k (ml_study)" { Invoke-Manage ml_study --market $Market --kind $k }
    }
    if ($NoStudies) { Add-Step 'ML lab studies' 'SKIPPED' 0 '-NoStudies' }

    # ------------------------------------------------------------------------------------------ 4 monitoring
    Invoke-Step 'Basket scorer (score_baskets)' { Invoke-Manage score_baskets --market $Market } -Skip:$NoMonitoring -SkipReason '-NoMonitoring'
    Invoke-Step 'Live-vs-backtest paper review (paper_review)' { Invoke-Manage paper_review --market $Market } -Skip:$NoMonitoring -SkipReason '-NoMonitoring'

    # ------------------------------------------------------------------------------------------ 5 report
    Invoke-Step 'Per-stock profit frequency (profit_frequency)' { Invoke-Manage profit_frequency --market $Market --out-dir $out }
}
finally {
    # -------------------------------------------------------------------------------------- summary files
    $total = ((Get-Date) - $runStart).TotalSeconds
    $failed = @($steps | Where-Object { $_.status -eq 'FAILED' })
    if ($failed.Count -gt 0) { $exitCode = 1 }
    $okCount = @($steps | Where-Object { $_.status -eq 'OK' }).Count
    $skippedCount = @($steps | Where-Object { $_.status -eq 'SKIPPED' }).Count
    $summary = [ordered]@{
        date = $date; market = $Market; startedAt = $runStart.ToString('s'); finishedAt = (Get-Date).ToString('s')
        seconds = [math]::Round($total); tradingDay = $script:tradingDay; lastSession = $script:lastSession
        ok = $okCount; failed = $failed.Count; skipped = $skippedCount
        steps = @($steps)
    }
    $summary | ConvertTo-Json -Depth 4 | Set-Content -Path (Join-Path $out 'summary.json') -Encoding UTF8

    $md = New-Object System.Collections.Generic.List[string]
    $md.Add("# TrdoMode nightly run $date")
    $md.Add('')
    $md.Add(("Started {0}, finished {1}, {2} min. Trading day: {3}. Last stored session: {4}. Steps OK {5}, failed {6}, skipped {7}." -f $runStart.ToString('HH:mm'), (Get-Date).ToString('HH:mm'), [math]::Round($total / 60), $script:tradingDay, $script:lastSession, $okCount, $failed.Count, $skippedCount))
    $md.Add('')
    $md.Add('| Step | Status | Seconds | Note |')
    $md.Add('| --- | --- | ---: | --- |')
    foreach ($s in $steps) { $md.Add(("| {0} | {1} | {2} | {3} |" -f $s.step, $s.status, $s.seconds, ($s.note -replace '\|', '/'))) }
    $md.Add('')
    $md.Add('## Files')
    $md.Add('')
    $md.Add("- Per-stock profit frequency: ``reports\nightly\$date\profit-frequency.csv`` (and .json, .md)")
    $md.Add("- Daily picks Excel: ``reports\daily-picks\TrdoMode-Daily-Picks-$date.xlsx``")
    $md.Add("- Decision-engine scan: ``reports\daily-picks\quant\quant-scan-$date.csv``")
    $md.Add("- Data quality: ``reports\data-quality\dq-$date.json``; bhavcopy: ``reports\data-quality\bhavcopy-*.json``")
    $md.Add("- Basket scores: ``reports\daily-picks\history\basket-scores.json``; paper review: ``reports\paper-review\latest.json``")
    $md.Add("- Full log: ``reports\nightly\$date\run.log``")
    $pf = Join-Path $out 'profit-frequency.md'
    if (Test-Path $pf) { $md.Add(''); foreach ($line in (Get-Content $pf -Encoding UTF8)) { $md.Add($line) } }
    $md | Set-Content -Path (Join-Path $out 'summary.md') -Encoding UTF8

    Write-Host "`n================ Nightly run $date finished in $([math]::Round($total / 60)) min: $okCount OK, $($failed.Count) failed, $skippedCount skipped ================" -ForegroundColor Cyan
    $steps | Format-Table -AutoSize | Out-String | Write-Host
    Write-Host "Summary: $(Join-Path $out 'summary.md')"
    Stop-Transcript | Out-Null
    Remove-Item $lock -ErrorAction SilentlyContinue
}
exit $exitCode
