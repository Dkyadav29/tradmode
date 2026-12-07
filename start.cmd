@echo off
rem TrdoMode: start everything (MariaDB check, Django backend + market feed, Vite frontend) and open the app.
rem   start.cmd            development: API on :8000, app on http://localhost:5173
rem   start.cmd prod       build the frontend, serve app + API together on http://127.0.0.1:8000
rem   start.cmd -Stop      stop the servers (same as stop.cmd)
setlocal
set "MODE=dev"
if /i "%~1"=="prod" ( set "MODE=prod" & shift )
if /i "%~1"=="dev"  ( set "MODE=dev"  & shift )
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\dev\start.ps1" -Mode %MODE% %1 %2 %3
if errorlevel 1 (
  echo.
  echo Something failed; read the message above.
  pause
)
endlocal
