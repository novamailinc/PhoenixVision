param([switch]$Wait)
$ErrorActionPreference = 'Continue'
$InstallDir = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $InstallDir 'data'
$TokenPath = Join-Path $DataDir 'token.txt'
if (-not (Test-Path $TokenPath)) {
  Write-Host 'Phoenix Vision has not been started yet, so no token exists.'
} else {
  $Token = (Get-Content $TokenPath -Raw).Trim()
  try {
    $State = Invoke-RestMethod -Uri 'http://127.0.0.1:8765/state' `
      -Headers @{ Authorization = "Bearer $Token" } -TimeoutSec 5
    $State | ConvertTo-Json -Depth 6
  } catch {
    Write-Host 'Phoenix Vision is not running.'
    Write-Host $_.Exception.Message
  }
}
if ($Wait) { Read-Host 'Press Enter to close' }
