$ErrorActionPreference = 'Continue'
$InstallDir = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $InstallDir 'data'
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
$LogPath = Join-Path $DataDir 'watchdog.log'
$StopPath = Join-Path $DataDir 'STOP'
. (Join-Path $PSScriptRoot 'common.ps1')
$Backoff = 5

while ($true) {
  if (Test-Path $StopPath) { break }
  if (Test-PhoenixHealth) {
    $Backoff = 5
  } else {
    $Stamp = (Get-Date).ToString('o')
    Add-Content -Path $LogPath -Value "$Stamp Phoenix Vision was down. Restart requested. Next check in $Backoff seconds."
    Start-Process powershell.exe -WindowStyle Minimized -ArgumentList @(
      '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
      "`"$InstallDir\windows\start.ps1`"", '-NoBrowser', '-NoWatchdog'
    )
    Start-Sleep -Seconds $Backoff
    $Backoff = [Math]::Min(60, $Backoff * 2)
    continue
  }
  Start-Sleep -Seconds 5
}
