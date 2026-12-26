# Keeps Chrome and the monitor running. Started by the task "VisaMonitor"; can also be run by hand.
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$port = 9222
$env:BROWSER_CDP_URL = "http://127.0.0.1:$port"
$env:AUTOSTART = "1"
$env:PYTHONIOENCODING = "utf-8"

$chrome = @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
            "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
            "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $chrome) { throw "Google Chrome is not installed." }

function Test-Chrome {
    try { Invoke-WebRequest "http://127.0.0.1:$port/json/version" -UseBasicParsing -TimeoutSec 5 | Out-Null; return $true }
    catch { return $false }
}

$monitor = $null
while ($true) {
    if (-not (Test-Chrome)) {
        Start-Process $chrome -ArgumentList "--remote-debugging-port=$port", "--user-data-dir=`"$env:USERPROFILE\visa-chrome`"", "--no-first-run", "about:blank"
        Start-Sleep -Seconds 10
    }
    if ($null -eq $monitor -or $monitor.HasExited) {
        $monitor = Start-Process "$root\.venv\Scripts\python.exe" -ArgumentList "app.py" -WorkingDirectory $root -PassThru
    }
    Start-Sleep -Seconds 30
}
