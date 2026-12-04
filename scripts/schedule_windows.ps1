# Register the weekly pipeline run in Windows Task Scheduler.
#
# Run it yourself (no admin rights needed; the task runs as you):
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\schedule_windows.ps1
# Remove it again with scripts\unschedule_windows.ps1.
#
# The task "TrendRadarWeekly" runs scripts\run_weekly.ps1 every Monday at
# 09:00 India time (IST). Task Scheduler works in the PC's LOCAL time, so the
# time is converted here; on a PC set to IST it is simply Monday 09:00.
# If the PC is off at that time, the task runs as soon as it is back on.

$ErrorActionPreference = "Stop"
$TaskName = "TrendRadarWeekly"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Runner = Join-Path $PSScriptRoot "run_weekly.ps1"

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Write-Host "Task '$TaskName' already exists. Run scripts\unschedule_windows.ps1 first to replace it."
    exit 1
}

# Next Monday 09:00 in India Standard Time -> the same moment in local time.
$ist = [TimeZoneInfo]::FindSystemTimeZoneById("India Standard Time")
$today = [DateTime]::Today
$daysToMonday = (1 - [int]$today.DayOfWeek + 7) % 7
$mondayIst = [DateTime]::SpecifyKind($today.AddDays($daysToMonday).AddHours(9),
                                     [DateTimeKind]::Unspecified)
$local = [TimeZoneInfo]::ConvertTime($mondayIst, $ist, [TimeZoneInfo]::Local)

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$Runner`"" `
    -WorkingDirectory $ProjectRoot
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $local.DayOfWeek -At $local
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings `
    -Description "Trend-to-Opportunity Radar: weekly pipeline (python -m scripts.run_pipeline)" | Out-Null

Write-Host "Registered '$TaskName': every $($local.DayOfWeek) at $($local.ToString('HH:mm')) local time (= Monday 09:00 IST)."
Write-Host "Logs: $ProjectRoot\data\logs\pipeline_<date>.log"
