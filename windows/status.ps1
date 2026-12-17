param([switch]$Wait)
$ErrorActionPreference = 'Continue'
$InstallDir = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $InstallDir 'data'
. (Join-Path $PSScriptRoot 'common.ps1')

$Health = Get-PhoenixComponentHealth $DataDir
$AllOk = $true
foreach ($Name in @('engine', 'console', 'tray', 'watchdog')) {
  $Component = $Health[$Name]
  if ($Component.ok) {
    if ($Component.pid -gt 0) {
      Write-Host "$Name ok, pid $($Component.pid) identity verified."
    } else {
      Write-Host "$Name ok by health check, no verified pid record."
    }
  } else {
    $AllOk = $false
    Write-Host "$Name down."
  }
}
$Generation = Get-PhoenixGeneration $DataDir
if (Test-Path (Join-Path $DataDir 'STOP')) {
  Write-Host "Stop recorded at generation $Generation."
} else {
  Write-Host "No stop recorded. Lifecycle generation $Generation."
}

$TokenPath = Join-Path $DataDir 'token.txt'
if (-not (Test-Path $TokenPath)) {
  Write-Host 'Phoenix Vision has not been started yet, so no token exists.'
} elseif ($Health.engine.ok) {
  $Token = (Get-Content $TokenPath -Raw).Trim()
  try {
    $State = Invoke-RestMethod -Uri 'http://127.0.0.1:8765/state' `
      -Headers @{ Authorization = "Bearer $Token" } -TimeoutSec 5
    $State | ConvertTo-Json -Depth 6
  } catch {
    Write-Host 'Phoenix Vision engine state could not be read.'
    Write-Host $_.Exception.Message
  }
}
if ($Wait) { Read-Host 'Press Enter to close' }
if ($AllOk) { exit 0 }
exit 1
