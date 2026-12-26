# One-time setup on the Windows machine. Run in PowerShell "as administrator", from the project folder:
#   powershell -ExecutionPolicy Bypass -File windows\setup.ps1
# It installs the Python packages, sets the clock to Pakistan time, stops the machine from sleeping,
# and registers a task that starts the monitor whenever this user signs in to Windows.
param([string]$TimeZone = "Pakistan Standard Time")
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    throw "Python is missing. Install Python 3.11 or newer from python.org, then run this again."
}
if (-not (Test-Path "$root\.venv")) {
    py -3 -m venv .venv
    if ($LASTEXITCODE) { throw "Could not create .venv" }
}
& "$root\.venv\Scripts\python.exe" -m pip install -r requirements.txt
if ($LASTEXITCODE) { throw "Installing the packages failed" }
if (-not (Test-Path "$root\.env")) {
    Copy-Item .env.example .env
    Write-Host "Created .env - fill it in before starting (see SERVER_SETUP.md)."
}

Set-TimeZone -Id $TimeZone
powercfg /change standby-timeout-ac 0
powercfg /change monitor-timeout-ac 0

$run = "-NoProfile -ExecutionPolicy Bypass -File `"$root\windows\run.ps1`""
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $run -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName "VisaMonitor" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null

Write-Host ""
Write-Host "Location of this machine:"
& "$root\.venv\Scripts\python.exe" location.py
Write-Host ""
Write-Host "Setup done. The monitor starts at the next sign-in, or now with: Start-ScheduledTask VisaMonitor"
