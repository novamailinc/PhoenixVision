$ErrorActionPreference = 'Stop'
$InstallDir = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $InstallDir 'data'
$ConfigPath = Join-Path $DataDir 'config.json'
$Port = 8765
if (Test-Path $ConfigPath) {
  $Config = Get-Content $ConfigPath -Raw | ConvertFrom-Json
  if ($Config.port) { $Port = [int]$Config.port }
}
$Token = (Get-Content (Join-Path $DataDir 'token.txt') -Raw).Trim()
try {
  $State = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/state" `
    -Headers @{ Authorization = "Bearer $Token" } -TimeoutSec 5
  $State | ConvertTo-Json -Depth 6
} catch {
  Write-Host 'Phoenix Vision is not running.'
  Write-Host $_.Exception.Message
}
Read-Host 'Press Enter to close'
