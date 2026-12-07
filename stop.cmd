@echo off
rem TrdoMode: stop the backend (:8000) and frontend (:5173) started by start.cmd. MariaDB stays running.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\dev\start.ps1" -Stop
