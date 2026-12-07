# Daily picks: refresh today's prices, run every TrdoMode system on every stock, write the Excel.
# Run after the market closes (after 16:00 IST):  powershell -ExecutionPolicy Bypass -File scripts\daily-picks\run.ps1
# Output: reports\daily-picks\TrdoMode-Daily-Picks-<date>.xlsx  (+ history\picks-<date>.json for later scoring)
# Env flags used by scripts\nightly\run_all.ps1: PICKS_SKIP_INGEST=1 (prices already refreshed), PICKS_ONLY=1 (stop after the Excel;
# the nightly script runs the recording, forecast and monitoring steps itself).
$ErrorActionPreference = 'Stop'
# After the close every model's past accuracy is recomputed on final prices; intraday runs reuse it.
if ((Get-Date).TimeOfDay -ge [timespan]'16:00') { $env:PICKS_FULL = '1' }
$root = Resolve-Path (Join-Path $PSScriptRoot '..\..')
$py = Join-Path $root 'backend\.venv\Scripts\python.exe'
$out = Join-Path $root 'reports\daily-picks'
$work = Join-Path $out 'work'
New-Item -ItemType Directory -Force $work, (Join-Path $out 'history') | Out-Null

Push-Location (Join-Path $root 'backend')
try {
    # Downloading 400+ stocks from Yahoo during the day gets the IP rate-limited (HTTP 429), which also stops
    # the app's live feed. So intraday runs use the prices already saved; after 16:00 one refresh is done.
    if ($env:PICKS_SKIP_INGEST) {
        Write-Host '1/4 Prices already refreshed by the caller (PICKS_SKIP_INGEST)'
    } elseif ($env:PICKS_FULL -or $env:PICKS_INGEST) {
        Write-Host '1/4 Refreshing daily prices...'
        & $py manage.py ingest_history --workers 2
        if ($LASTEXITCODE) { Write-Warning 'ingest_history reported errors; continuing with the prices saved so far' }
    } else {
        Write-Host '1/4 Intraday: using prices already saved (no Yahoo download)'
    }

    Write-Host '2/4 Exporting data...'
    $env:PICKS_DATASET = Join-Path $work 'dataset.json'
    & $py manage.py shell -c "exec(open(r'..\scripts\daily-picks\export.py', encoding='utf-8').read())"
    if ($LASTEXITCODE) { throw 'export failed' }
} finally { Pop-Location }

Push-Location $root
try {
    Write-Host '3/4 Running all models on every stock (about 5 minutes)...'
    npx esbuild scripts/daily-picks/picks.ts --bundle --platform=node --format=esm --alias:@=./src --outfile=reports/daily-picks/work/picks.mjs --log-level=warning
    if ($LASTEXITCODE) { throw 'bundle failed' }
    node reports/daily-picks/work/picks.mjs reports/daily-picks/work/dataset.json reports/daily-picks/work/picks.json
    if ($LASTEXITCODE) { throw 'picks failed' }

    Write-Host '4/4 Writing Excel...'
    & $py scripts/daily-picks/excel.py reports/daily-picks/work/picks.json reports/daily-picks reports/daily-picks/history
    if ($LASTEXITCODE) { throw 'excel failed' }
} finally { Pop-Location }

# After the close: store every model forecast for Super Admin tracking (never overwrites) and score any that are due.
# PICKS_ONLY=1 stops here (the nightly script runs these steps itself, with its own logging).
if ($env:PICKS_FULL -and -not $env:PICKS_ONLY) {
    Push-Location (Join-Path $root 'backend')
    try {
        Write-Host '5/6 Recording predictions for AI Model Monitoring...'
        & $py manage.py record_predictions (Join-Path $work 'picks.json')
        if ($LASTEXITCODE) { Write-Warning 'record_predictions failed' }
        & $py manage.py evaluate_predictions
        if ($LASTEXITCODE) { Write-Warning 'evaluate_predictions failed' }

        # Quant Lab -> Next session: refresh statements that are older than a week, score yesterday's forecasts
        # against today's bars, then forecast the next session for the whole universe (about 4 s per stock, ~35 minutes).
        Write-Host '6/6 Fundamentals refresh and next-session forecast...'
        & $py manage.py ingest_fundamentals --market IN --max-age-days 7
        if ($LASTEXITCODE) { Write-Warning 'ingest_fundamentals failed' }
        & $py manage.py forecast_next_session --market IN --universe all
        if ($LASTEXITCODE) { Write-Warning 'forecast_next_session failed' }

        # Read-only measurement: the data-quality scan, the basket scorer (every saved picks file against split- and
        # dividend-adjusted prices, NIFTY 50 and random baskets) and the weekly live-vs-backtest paper review of the
        # next-session forecaster. None of these change stored records; each writes a JSON report under reports\.
        Write-Host '7/7 Data quality, basket scorer, paper review...'
        & $py manage.py data_quality
        if ($LASTEXITCODE) { Write-Warning 'data_quality failed' }
        & $py manage.py score_baskets
        if ($LASTEXITCODE) { Write-Warning 'score_baskets failed' }
        & $py manage.py paper_review
        if ($LASTEXITCODE) { Write-Warning 'paper_review failed' }
    } finally { Pop-Location }
}
