# What the "TrendRadarWeekly" scheduled task runs (see schedule_windows.ps1).
# Can also be run by hand:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run_weekly.ps1
#
# Activates .venv, runs the whole pipeline and APPENDS its output to
# data\logs\pipeline_<yyyy-MM-dd>.log. The pipeline log never contains
# comment text (tag_themes prints counts only), and retention deletes logs
# older than 30 days.

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

& (Join-Path $ProjectRoot ".venv\Scripts\Activate.ps1")
$env:PYTHONIOENCODING = "utf-8"

New-Item -ItemType Directory -Force -Path "data\logs" | Out-Null
$log = "data\logs\pipeline_$(Get-Date -Format yyyy-MM-dd).log"

# cmd does the redirection, so the log is plain UTF-8 text (PowerShell 5.1's
# own ">>" would write UTF-16 and wrap error lines).
cmd /c "echo ===== run started %DATE% %TIME% >> `"$log`""
cmd /c "python -m scripts.run_pipeline >> `"$log`" 2>&1"
exit $LASTEXITCODE
