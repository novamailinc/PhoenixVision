param(
  [switch]$NoBrowser,
  [switch]$NoTray,
  [switch]$NoWatchdog,
  [int]$ExpectedGeneration = -1
)
$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $PSScriptRoot
$Data = Join-Path $Root 'data'
New-Item -ItemType Directory -Force -Path $Data | Out-Null
. (Join-Path $PSScriptRoot 'common.ps1')

# Claim this start under the lifecycle lock. A watchdog repair carries
# the generation it observed, so a stop that landed after that
# observation aborts this start instead of being undone by it.
$Generation = Claim-PhoenixStart $Data $ExpectedGeneration
if ($Generation -lt 0) {
  Write-Host 'Phoenix Vision start skipped because a newer stop or start already landed.'
  return
}
$Launched = @()

function Test-StartStillWanted {
  return (Test-PhoenixGenerationCurrent $Data $Generation)
}

function Undo-LaunchedComponents {
  foreach ($Name in $Launched) {
    $Verified = Get-PhoenixVerifiedPid $Data $Name
    if ($Verified -gt 0) { Stop-Process -Id $Verified -Force -ErrorAction SilentlyContinue }
    Remove-PhoenixPidFiles $Data $Name
  }
}

$Health = Get-PhoenixComponentHealth $Data
$EngineReady = $Health.engine.ok
if ($EngineReady -and $Health.console.ok -and ($NoTray -or $Health.tray.ok) -and
    ($NoWatchdog -or $Health.watchdog.ok)) {
  Write-Host 'Phoenix Vision is already running with every component healthy.'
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

if (-not (Test-StartStillWanted)) {
  Write-Host 'Phoenix Vision start cancelled because a stop landed during setup.'
  return
}

if (-not $EngineReady) {
  # A verified engine process that never became healthy is replaced.
  # An unverified pid is never touched because it may belong to
  # another program after pid reuse.
  $StaleEngine = Get-PhoenixVerifiedPid $Data 'engine.pid'
  if ($StaleEngine -gt 0) {
    foreach ($Attempt in 1..10) {
      Start-Sleep -Milliseconds 500
      if (Test-PhoenixHealth) { $EngineReady = $true; break }
    }
  }
  if (-not $EngineReady) {
    if (-not (Test-StartStillWanted)) {
      Write-Host 'Phoenix Vision start cancelled because a stop landed before the engine started.'
      return
    }
    if ($StaleEngine -gt 0) {
      Stop-Process -Id $StaleEngine -Force -ErrorAction SilentlyContinue
      Remove-PhoenixPidFiles $Data 'engine.pid'
    }
    $StopPath = Join-Path $Data 'STOP'
    $Engine = Join-Path $Root 'engine\phoenixvision.py'
    $EngineArgs = @($PythonInfo.Prefix) + @($Engine, 'serve', '--backend', 'auto', '--host', '127.0.0.1', '--port', '8765', '--token-file', $TokenPath, '--audit', (Join-Path $Data 'audit.jsonl'), '--stop-file', $StopPath, '--privacy-file', (Join-Path $Data 'privacy.json'), '--settings-file', (Join-Path $Data 'settings.json'), '--browser-profile', (Join-Path $Data 'browser-profile'), '--pid-file', (Join-Path $Data 'phoenixvision.pid'))
    $EngineProc = Start-Process $PythonInfo.Exe -WindowStyle Hidden -PassThru -ArgumentList $EngineArgs -RedirectStandardOutput (Join-Path $Data 'engine.log') -RedirectStandardError (Join-Path $Data 'engine.err.log')
    Save-PhoenixPid $Data 'engine.pid' $EngineProc.Id 'phoenixvision.py'
    $Launched += 'engine.pid'
    foreach ($Attempt in 1..60) {
      Start-Sleep -Milliseconds 500
      if (Test-PhoenixHealth) { $EngineReady = $true; break }
      if ($EngineProc.HasExited) { break }
      if (-not (Test-StartStillWanted)) { break }
    }
    if (-not (Test-StartStillWanted)) {
      Undo-LaunchedComponents
      Write-Host 'Phoenix Vision start cancelled because a stop landed while the engine started.'
      return
    }
    if (-not $EngineReady) {
      throw "Phoenix Vision engine did not start. Read $(Join-Path $Data 'engine.err.log') and send that file back."
    }
  }
}

if (-not (Test-PhoenixConsoleHealth)) {
  $StaleConsole = Get-PhoenixVerifiedPid $Data 'console.pid'
  $ConsoleReady = $false
  if ($StaleConsole -gt 0) {
    foreach ($Attempt in 1..10) {
      Start-Sleep -Milliseconds 500
      if (Test-PhoenixConsoleHealth) { $ConsoleReady = $true; break }
    }
  }
  if (-not $ConsoleReady) {
    if (-not (Test-StartStillWanted)) {
      Undo-LaunchedComponents
      Write-Host 'Phoenix Vision start cancelled because a stop landed before the console started.'
      return
    }
    if ($StaleConsole -gt 0) {
      Stop-Process -Id $StaleConsole -Force -ErrorAction SilentlyContinue
      Remove-PhoenixPidFiles $Data 'console.pid'
    }
    $Console = Join-Path $Root 'phoenix_console.py'
    $ConsoleArgs = @($PythonInfo.Prefix) + @($Console, '--host', '127.0.0.1', '--port', '8766', '--bridge', 'http://127.0.0.1:8765', '--token-file', $TokenPath)
    $ConsoleProc = Start-Process $PythonInfo.Exe -WindowStyle Hidden -PassThru -ArgumentList $ConsoleArgs -RedirectStandardOutput (Join-Path $Data 'console.log') -RedirectStandardError (Join-Path $Data 'console.err.log')
    Save-PhoenixPid $Data 'console.pid' $ConsoleProc.Id 'phoenix_console.py'
    $Launched += 'console.pid'
    foreach ($Attempt in 1..30) {
      Start-Sleep -Milliseconds 500
      if (Test-PhoenixConsoleHealth) { $ConsoleReady = $true; break }
      if ($ConsoleProc.HasExited) { break }
      if (-not (Test-StartStillWanted)) { break }
    }
    if (-not (Test-StartStillWanted)) {
      Undo-LaunchedComponents
      Write-Host 'Phoenix Vision start cancelled because a stop landed while the console started.'
      return
    }
    if (-not $ConsoleReady) {
      throw "Phoenix Vision console did not start. Read $(Join-Path $Data 'console.err.log') and send that file back."
    }
  }
}

if (-not (Test-StartStillWanted)) {
  Undo-LaunchedComponents
  Write-Host 'Phoenix Vision start cancelled because a stop landed before the tray and watchdog started.'
  return
}
if (-not $NoTray -and -not (Test-PhoenixPidAlive $Data 'tray.pid')) {
  $TrayProc = Start-Process powershell.exe -WindowStyle Hidden -PassThru -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$Root\windows\tray.ps1`"")
  Save-PhoenixPid $Data 'tray.pid' $TrayProc.Id 'tray.ps1'
  $Launched += 'tray.pid'
}
if (-not $NoWatchdog -and -not (Test-PhoenixPidAlive $Data 'watchdog.pid')) {
  $WatchdogProc = Start-Process powershell.exe -WindowStyle Hidden -PassThru -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$Root\windows\watchdog.ps1`"")
  Save-PhoenixPid $Data 'watchdog.pid' $WatchdogProc.Id 'watchdog.ps1'
  $Launched += 'watchdog.pid'
}

if (-not (Test-StartStillWanted)) {
  Undo-LaunchedComponents
  Write-Host 'Phoenix Vision start cancelled because a stop landed at the end of startup.'
  return
}
if (-not $NoBrowser) { Start-Process 'http://127.0.0.1:8766' }
Write-Host 'Phoenix Vision is running and disarmed. Arm it from the window or the tray icon.'
Write-Host 'Console: http://127.0.0.1:8766'
