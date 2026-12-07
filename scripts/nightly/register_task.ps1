<#
.SYNOPSIS
  Register (or remove) the Windows Task Scheduler job that runs scripts\nightly\run_all.ps1 every evening.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\nightly\register_task.ps1                 # daily at 20:00
  powershell -ExecutionPolicy Bypass -File scripts\nightly\register_task.ps1 -At 21:30
  powershell -ExecutionPolicy Bypass -File scripts\nightly\register_task.ps1 -ExtraArgs '-ResearchBudget 30'
  powershell -ExecutionPolicy Bypass -File scripts\nightly\register_task.ps1 -Unregister

.NOTES
  The task runs as the current user while they are logged on (no password is stored). If the PC was off or asleep at
  the start time, StartWhenAvailable runs it at the next opportunity and WakeToRun wakes a sleeping PC. The
  weekday "TrdoMode daily picks" task (loop.ps1 from 09:00) is independent and is left untouched.
#>
param(
    [string]$At = '20:00',
    [string]$TaskName = 'TrdoMode nightly',
    [string]$ExtraArgs = '',
    [switch]$Unregister
)
$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot 'run_all.ps1'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path

if ($Unregister) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed scheduled task '$TaskName'."
    exit 0
}

$argument = "-NoProfile -ExecutionPolicy Bypass -File `"$script`" $ExtraArgs".Trim()
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $argument -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 10)
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force `
    -Description 'TrdoMode: refresh market data, run every AI/quant module on every stock, score past calls, write reports\nightly\<date>.' | Out-Null
$info = Get-ScheduledTaskInfo -TaskName $TaskName
Write-Host "Registered '$TaskName': daily at $At, next run $($info.NextRunTime). Script: $script"
Write-Host "Remove with: powershell -ExecutionPolicy Bypass -File scripts\nightly\register_task.ps1 -Unregister"
