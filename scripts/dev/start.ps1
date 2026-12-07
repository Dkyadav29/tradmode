<#
.SYNOPSIS
  Start everything TrdoMode needs on this PC with one command: MariaDB, the Django backend (API + market feed) and the
  Vite frontend, then open the app in the browser. Also stops them (-Stop).

.DESCRIPTION
  dev  (default)  backend  http://127.0.0.1:8000  (runserver; the market feed runs inside it, MARKET_FEED_IN_WEB=true)
                  frontend http://localhost:5173  (npm run dev; Vite proxies /api to the backend)
  prod            npm run build, then the backend alone serves the built site and the API on http://127.0.0.1:8000

  Each server opens in its own window titled "TrdoMode backend" / "TrdoMode frontend" so its log stays visible.
  A server that is already listening is left alone (no duplicate). Nothing here places orders.

.PARAMETER Mode       dev | prod. Default dev.
.PARAMETER Stop       Stop the backend and frontend started by this script (and anything else on ports 8000 / 5173).
.PARAMETER NoBrowser  Do not open the browser.
.PARAMETER NoMigrate  Skip `manage.py migrate` before starting the backend.

.EXAMPLE
  start.cmd                 # double-click, or from a terminal
  start.cmd prod
  stop.cmd
#>
param(
    [ValidateSet('dev', 'prod')][string]$Mode = 'dev',
    [switch]$Stop,
    [switch]$NoBrowser,
    [switch]$NoMigrate
)
$ErrorActionPreference = 'Continue'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$backend = Join-Path $root 'backend'
$py = Join-Path $backend '.venv\Scripts\python.exe'
$BACKEND_PORT = 8000
$FRONTEND_PORT = 5173
$HEALTH = "http://127.0.0.1:$BACKEND_PORT/api/v1/health"

function Write-Step([string]$msg) { Write-Host ("[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $msg) -ForegroundColor Cyan }
function Write-Ok([string]$msg) { Write-Host ("        {0}" -f $msg) -ForegroundColor Green }
function Write-Warn2([string]$msg) { Write-Host ("        {0}" -f $msg) -ForegroundColor Yellow }

function Get-ListenerPids([int]$port) {
    try {
        return @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction Stop | Select-Object -ExpandProperty OwningProcess -Unique)
    } catch { return @() }
}

function Stop-Listener([int]$port, [string]$label) {
    $pids = Get-ListenerPids $port
    if (-not $pids.Count) { Write-Ok "$label : nothing listening on port $port"; return }
    foreach ($procId in $pids) {
        $p = Get-Process -Id $procId -ErrorAction SilentlyContinue
        if ($p) {
            Write-Ok ("{0} : stopping {1} (pid {2}) on port {3}" -f $label, $p.ProcessName, $procId, $port)
            Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
        }
    }
}

function Stop-Windows() {
    # The console windows this script opened (the servers inside them are stopped above).
    Get-Process cmd, powershell -ErrorAction SilentlyContinue |
        Where-Object { $_.MainWindowTitle -like 'TrdoMode backend*' -or $_.MainWindowTitle -like 'TrdoMode frontend*' } |
        ForEach-Object { Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue }
}

function Start-InWindow([string]$title, [string]$workdir, [string]$command) {
    # cmd /k keeps the window open after the command ends, so an error stays readable.
    $inner = 'title ' + $title + ' && cd /d "' + $workdir + '" && ' + $command
    Start-Process -FilePath 'cmd.exe' -ArgumentList '/k', $inner -WorkingDirectory $workdir | Out-Null
}

function Wait-Health([int]$seconds) {
    # Any HTTP answer means the backend is serving (the health view itself asks for a login and returns 401 to anonymous callers).
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $r = Invoke-WebRequest -Uri $HEALTH -UseBasicParsing -TimeoutSec 3
            if ($r.StatusCode -ge 200) { return $true }
        } catch {
            if ($_.Exception.Response -and $_.Exception.Response.StatusCode) { return $true }
        }
        Start-Sleep -Seconds 2
    }
    return $false
}

# ------------------------------------------------------------------------------------------------ stop
if ($Stop) {
    Write-Step 'Stopping TrdoMode'
    Stop-Listener $FRONTEND_PORT 'frontend'
    Stop-Listener $BACKEND_PORT 'backend'
    Start-Sleep -Milliseconds 500
    Stop-Windows
    Write-Ok 'Done. MariaDB is left running (it is a Windows service).'
    exit 0
}

# ------------------------------------------------------------------------------------------------ preflight
Write-Step "Starting TrdoMode ($Mode) from $root"
if (-not (Test-Path $py)) {
    Write-Host "Python venv not found: $py" -ForegroundColor Red
    Write-Host 'Create it once:  cd backend && python -m venv .venv && .venv\Scripts\pip install -r requirements.txt' -ForegroundColor Red
    exit 1
}
if (-not (Test-Path (Join-Path $backend '.env'))) {
    Write-Host 'backend\.env is missing (copy backend\.env.example and set DJANGO_SECRET_KEY and DATABASE_URL).' -ForegroundColor Red
    exit 1
}
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
    Write-Host 'npm not found on PATH (install Node 18+).' -ForegroundColor Red
    exit 1
}
if (-not (Test-Path (Join-Path $root 'node_modules'))) {
    Write-Step 'node_modules missing: running npm install (one time)'
    Push-Location $root
    try { npm install } finally { Pop-Location }
}

# ------------------------------------------------------------------------------------------------ 1. database
Write-Step 'Database (MariaDB service)'
$svc = Get-Service | Where-Object { $_.Name -match 'MariaDB|mysql' } | Select-Object -First 1
if (-not $svc) {
    Write-Warn2 'No MariaDB/MySQL service found; assuming the database runs elsewhere (DATABASE_URL in backend\.env).'
} elseif ($svc.Status -eq 'Running') {
    Write-Ok "$($svc.Name) is running"
} else {
    Write-Warn2 "$($svc.Name) is $($svc.Status); starting it..."
    try {
        Start-Service -Name $svc.Name -ErrorAction Stop
        $svc.WaitForStatus('Running', [timespan]'00:00:30')
        Write-Ok "$($svc.Name) started"
    } catch {
        Write-Host "Could not start $($svc.Name): $($_.Exception.Message)" -ForegroundColor Red
        Write-Host "Start it from an administrator prompt:  net start $($svc.Name)" -ForegroundColor Red
        exit 1
    }
}

# ------------------------------------------------------------------------------------------------ 2. frontend build (prod)
if ($Mode -eq 'prod') {
    Write-Step 'Building the frontend (npm run build) so the backend can serve it on :8000'
    Push-Location $root
    try {
        npm run build
        if ($LASTEXITCODE -ne 0) { Write-Host 'Frontend build failed; see the output above.' -ForegroundColor Red; exit 1 }
    } finally { Pop-Location }
    Write-Ok 'Built to dist\'
}

# ------------------------------------------------------------------------------------------------ 3. backend
Write-Step "Backend (Django API + market feed) on http://127.0.0.1:$BACKEND_PORT"
if ((Get-ListenerPids $BACKEND_PORT).Count) {
    Write-Ok 'Already running; leaving it alone'
} else {
    $migrate = if ($NoMigrate) { '' } else { '"' + $py + '" manage.py migrate --noinput && ' }
    Start-InWindow 'TrdoMode backend' $backend ($migrate + '"' + $py + '" manage.py runserver 127.0.0.1:' + $BACKEND_PORT)
    Write-Ok 'Started in its own window ("TrdoMode backend")'
}

# ------------------------------------------------------------------------------------------------ 4. frontend (dev)
if ($Mode -eq 'dev') {
    Write-Step "Frontend (Vite dev server) on http://localhost:$FRONTEND_PORT"
    if ((Get-ListenerPids $FRONTEND_PORT).Count) {
        Write-Ok 'Already running; leaving it alone'
    } else {
        Start-InWindow 'TrdoMode frontend' $root 'npm run dev'
        Write-Ok 'Started in its own window ("TrdoMode frontend")'
    }
}

# ------------------------------------------------------------------------------------------------ 5. wait + open
Write-Step 'Waiting for the backend to answer'
if (Wait-Health 90) {
    Write-Ok "Backend healthy: $HEALTH"
} else {
    Write-Warn2 'Backend did not answer within 90 s; look at the "TrdoMode backend" window for the error.'
}
$url = if ($Mode -eq 'dev') { "http://localhost:$FRONTEND_PORT" } else { "http://127.0.0.1:$BACKEND_PORT" }
if ($Mode -eq 'dev') {
    $deadline = (Get-Date).AddSeconds(60)
    while ((Get-Date) -lt $deadline -and -not (Get-ListenerPids $FRONTEND_PORT).Count) { Start-Sleep -Seconds 1 }
}
Write-Host ''
Write-Host "TrdoMode is up:  $url" -ForegroundColor Green
Write-Host "  API / admin:   http://127.0.0.1:$BACKEND_PORT/api/v1/   http://127.0.0.1:$BACKEND_PORT/admin/"
Write-Host '  Stop:          stop.cmd   (or start.cmd -Stop)'
Write-Host '  Logs:          the "TrdoMode backend" and "TrdoMode frontend" windows'
if (-not $NoBrowser) { Start-Process $url }
