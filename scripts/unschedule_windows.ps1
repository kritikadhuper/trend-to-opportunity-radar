# Remove the weekly "TrendRadarWeekly" task registered by schedule_windows.ps1.
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\unschedule_windows.ps1

$TaskName = "TrendRadarWeekly"

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed task '$TaskName'."
} else {
    Write-Host "Task '$TaskName' does not exist; nothing to remove."
}
