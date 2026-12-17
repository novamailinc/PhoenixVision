param(
  [switch]$NoBrowser,
  [switch]$NoTray,
  [switch]$NoWatchdog
)
$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $PSScriptRoot
$Data = Join-Path $Root 'data'
New-Item -ItemType Directory -Force -Path $Data | Out-Null
. (Join-Path $PSScriptRoot 'common.ps1')

if (Test-PhoenixHealth) {
  Write-Host 'Phoenix Vision is already running.'
  if (-not $NoBrowser) { Start-Process 'http://127.0.0.1:8766' }
  return
}

$PythonInfo = Get-PhoenixPython
if (-not $PythonInfo) { $PythonInfo = Install-PhoenixPython }
if (-not (Test-PhoenixDependencies $PythonInfo)) {
  Install-PhoenixDependencies $PythonInfo
}

$TokenPath = Join-Path $Data 'token.txt'
if (-not (Test-Path $TokenPath)) {
  $Bytes = New-Object byte[] 32
  $Rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
  try { $Rng.GetBytes($Bytes) } finally { $Rng.Dispose() }
  [Convert]::ToBase64String($Bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_') | Set-Content $TokenPath -Encoding ASCII
}
# The token guards full computer control. Restrict it to this user.
icacls $TokenPath /inheritance:r /grant:r "$env:USERNAME`:(R,W)" | Out-Null

foreach ($Name in @('privacy.json', 'settings.json')) {
  $Path = Join-Path $Data $Name
  if (-not (Test-Path $Path)) {
    if ($Name -eq 'privacy.json') { '{"zones":[],"blocked_window_terms":[]}' | Set-Content $Path -Encoding ASCII }
    else { '{"action_speed":"fastest","mouse_speed":5,"typing_speed":5,"voice_muted":false,"custom_instructions":"","frame_pump_fps":60,"stream_fps":60,"stream_width":1366,"stream_quality":78,"stream_delta":true,"voice_chunk_seconds":1.5,"full_takeover":false,"accuracy_mode":"maximum"}' | Set-Content $Path -Encoding ASCII }
  }
}
$StopPath = Join-Path $Data 'STOP'
if (Test-Path $StopPath) { Remove-Item $StopPath -Force }

$Engine = Join-Path $Root 'engine\phoenixvision.py'
$Console = Join-Path $Root 'phoenix_console.py'
$EngineArgs = @($PythonInfo.Prefix) + @($Engine, 'serve', '--backend', 'auto', '--host', '127.0.0.1', '--port', '8765', '--token-file', $TokenPath, '--audit', (Join-Path $Data 'audit.jsonl'), '--stop-file', $StopPath, '--privacy-file', (Join-Path $Data 'privacy.json'), '--settings-file', (Join-Path $Data 'settings.json'), '--browser-profile', (Join-Path $Data 'browser-profile'), '--pid-file', (Join-Path $Data 'phoenixvision.pid'))
$EngineProc = Start-Process $PythonInfo.Exe -WindowStyle Hidden -PassThru -ArgumentList $EngineArgs -RedirectStandardOutput (Join-Path $Data 'engine.log') -RedirectStandardError (Join-Path $Data 'engine.err.log')
Save-PhoenixPid $Data 'engine.pid' $EngineProc.Id

$Healthy = $false
foreach ($Attempt in 1..30) {
  Start-Sleep -Milliseconds 500
  if (Test-PhoenixHealth) { $Healthy = $true; break }
  if ($EngineProc.HasExited) { break }
}
if (-not $Healthy) {
  throw "Phoenix Vision engine did not start. Read $(Join-Path $Data 'engine.err.log') and send that file back."
}

$ConsoleArgs = @($PythonInfo.Prefix) + @($Console, '--host', '127.0.0.1', '--port', '8766', '--bridge', 'http://127.0.0.1:8765', '--token-file', $TokenPath)
$ConsoleProc = Start-Process $PythonInfo.Exe -WindowStyle Hidden -PassThru -ArgumentList $ConsoleArgs -RedirectStandardOutput (Join-Path $Data 'console.log') -RedirectStandardError (Join-Path $Data 'console.err.log')
Save-PhoenixPid $Data 'console.pid' $ConsoleProc.Id

if (-not $NoTray -and -not (Test-PhoenixPidAlive $Data 'tray.pid')) {
  $TrayProc = Start-Process powershell.exe -WindowStyle Hidden -PassThru -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$Root\windows\tray.ps1`"")
  Save-PhoenixPid $Data 'tray.pid' $TrayProc.Id
}
if (-not $NoWatchdog -and -not (Test-PhoenixPidAlive $Data 'watchdog.pid')) {
  $WatchdogProc = Start-Process powershell.exe -WindowStyle Hidden -PassThru -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$Root\windows\watchdog.ps1`"")
  Save-PhoenixPid $Data 'watchdog.pid' $WatchdogProc.Id
}

Start-Sleep -Seconds 1
if (-not $NoBrowser) { Start-Process 'http://127.0.0.1:8766' }
Write-Host 'Phoenix Vision is running and disarmed. Arm it from the window or the tray icon.'
Write-Host 'Console: http://127.0.0.1:8766'
