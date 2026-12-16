$ErrorActionPreference = 'Continue'
$InstallDir = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $InstallDir 'data'
$ConfigPath = Join-Path $DataDir 'config.json'
$Port = 8765
if (Test-Path $ConfigPath) {
  $Config = Get-Content $ConfigPath -Raw | ConvertFrom-Json
  if ($Config.port) { $Port = [int]$Config.port }
}
$LogPath = Join-Path $DataDir 'watchdog.log'
$StopPath = Join-Path $DataDir 'STOP'

while ($true) {
  if (-not (Test-Path $StopPath)) {
    $Healthy = $false
    try {
      $Health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
      $Healthy = [bool]$Health.ok
    } catch {
      $Healthy = $false
    }
    if (-not $Healthy) {
      $Stamp = (Get-Date).ToString('o')
      Add-Content -Path $LogPath -Value "$Stamp Phoenix Vision was down. Restart requested."
      Start-Process powershell.exe -WindowStyle Minimized -ArgumentList @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$InstallDir\windows\start.ps1`""
      )
      Start-Sleep -Seconds 8
    }
  }
  Start-Sleep -Seconds 5
}
