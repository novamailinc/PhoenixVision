$ErrorActionPreference = 'Stop'
$InstallDir = $PSScriptRoot
$DataDir = Join-Path $InstallDir 'data'
$ConfigPath = Join-Path $DataDir 'config.json'
$Port = 8765
if (Test-Path $ConfigPath) {
  $Config = Get-Content $ConfigPath -Raw | ConvertFrom-Json
  if ($Config.port) { $Port = [int]$Config.port }
}

try {
  $Health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
  if ($Health.ok) {
    Write-Host 'Phoenix Vision is already running.'
    exit 0
  }
} catch {}

$StopPath = Join-Path $DataDir 'STOP'
if (Test-Path $StopPath) { Remove-Item $StopPath -Force }

$PythonCommand = $null
$PythonArgs = @()
$Py = Get-Command py -ErrorAction SilentlyContinue
$Python = Get-Command python -ErrorAction SilentlyContinue
if ($Py) {
  $PythonCommand = $Py.Source
  $PythonArgs = @('-3')
} elseif ($Python) {
  $PythonCommand = $Python.Source
} else {
  Write-Host 'Python 3.10 or later was not found on this PC.'
  Read-Host 'Press Enter to close'
  exit 2
}

$LogPath = Join-Path $DataDir 'phoenixvision.log'
Write-Host 'Phoenix Vision is starting disarmed.'
Write-Host 'Emergency stop keys are Ctrl plus Alt plus Shift plus Escape.'
& $PythonCommand @PythonArgs (Join-Path $InstallDir 'phoenixvision.py') serve `
  --backend windows `
  --host 127.0.0.1 `
  --port $Port `
  --token-file (Join-Path $DataDir 'token.txt') `
  --audit (Join-Path $DataDir 'audit.jsonl') `
  --stop-file $StopPath `
  --privacy-file (Join-Path $DataDir 'privacy.json') `
  --settings-file (Join-Path $DataDir 'settings.json') `
  --browser-profile (Join-Path $DataDir 'browser-profile') `
  --pid-file (Join-Path $DataDir 'phoenixvision.pid') 2>&1 |
  Tee-Object -FilePath $LogPath -Append
