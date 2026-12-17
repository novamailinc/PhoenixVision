$ErrorActionPreference = 'Continue'
$InstallDir = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $InstallDir 'data'
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
New-Item -ItemType File -Force -Path (Join-Path $DataDir 'STOP') | Out-Null

$TokenPath = Join-Path $DataDir 'token.txt'
if (Test-Path $TokenPath) {
  $Token = (Get-Content $TokenPath -Raw).Trim()
  try {
    Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8765/stop' `
      -Headers @{ Authorization = "Bearer $Token" } `
      -ContentType 'application/json' `
      -Body '{"reason":"stop shortcut used"}' -TimeoutSec 5 | Out-Null
  } catch {}
}

foreach ($Name in @('watchdog.pid', 'tray.pid', 'console.pid', 'engine.pid', 'phoenixvision.pid')) {
  $PidPath = Join-Path $DataDir $Name
  if (Test-Path $PidPath) {
    try {
      $ProcessId = [int](Get-Content $PidPath -Raw)
      $Process = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
      if ($Process) { Stop-Process -Id $ProcessId -Force }
    } catch {}
    Remove-Item $PidPath -Force -ErrorAction SilentlyContinue
  }
}
Write-Host 'Phoenix Vision stopped and disarmed.'
