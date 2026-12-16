$ErrorActionPreference = 'Continue'
$InstallDir = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $InstallDir 'data'
$ConfigPath = Join-Path $DataDir 'config.json'
$Port = 8765
if (Test-Path $ConfigPath) {
  $Config = Get-Content $ConfigPath -Raw | ConvertFrom-Json
  if ($Config.port) { $Port = [int]$Config.port }
}

New-Item -ItemType File -Force -Path (Join-Path $DataDir 'STOP') | Out-Null
$TokenPath = Join-Path $DataDir 'token.txt'
if (Test-Path $TokenPath) {
  $Token = (Get-Content $TokenPath -Raw).Trim()
  try {
    Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$Port/stop" `
      -Headers @{ Authorization = "Bearer $Token" } `
      -ContentType 'application/json' `
      -Body '{"reason":"stop shortcut used"}' -TimeoutSec 5 | Out-Null
  } catch {}
}

$PidPath = Join-Path $DataDir 'phoenixvision.pid'
if (Test-Path $PidPath) {
  $ProcessId = [int](Get-Content $PidPath -Raw)
  Start-Sleep -Milliseconds 500
  $Process = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
  if ($Process) { Stop-Process -Id $ProcessId -Force }
}
Write-Host 'Phoenix Vision stopped and disarmed.'
Start-Sleep -Seconds 2
