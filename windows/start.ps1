$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $PSScriptRoot
$Data = Join-Path $Root 'data'
New-Item -ItemType Directory -Force -Path $Data | Out-Null
$Python = (Get-Command py -ErrorAction SilentlyContinue).Source
if (-not $Python) { $Python = (Get-Command python -ErrorAction SilentlyContinue).Source }
if (-not $Python) {
  Write-Host 'Python was not found. Installing Python with winget.'
  winget install --id Python.Python.3.12 --exact --silent --accept-package-agreements --accept-source-agreements
  $Python = (Get-Command py -ErrorAction SilentlyContinue).Source
}
if (-not $Python) { throw 'Python could not be installed automatically.' }

cmd.exe /c "`"$Python`" -3 -c ""import pyautogui, PIL, playwright, websockets, sounddevice"" >nul 2>nul"
if ($LASTEXITCODE -ne 0) {
  Write-Host 'Installing Phoenix Vision dependencies automatically.'
  & $Python -3 -m pip install --upgrade pip pyautogui pillow playwright websockets sounddevice
}
cmd.exe /c "`"$Python`" -3 -c ""import pyautogui, PIL, playwright, websockets, sounddevice; print('Dependencies ready')"""
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation did not complete.' }

$TokenPath = Join-Path $Data 'token.txt'
if (-not (Test-Path $TokenPath)) {
  $Bytes = New-Object byte[] 32
  $Rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
  try { $Rng.GetBytes($Bytes) } finally { $Rng.Dispose() }
  [Convert]::ToBase64String($Bytes).TrimEnd('=').Replace('+','-').Replace('/','_') | Set-Content $TokenPath -Encoding ASCII
}
foreach ($Name in @('privacy.json','settings.json')) {
  $Path = Join-Path $Data $Name
  if (-not (Test-Path $Path)) {
    if ($Name -eq 'privacy.json') { '{"zones":[],"blocked_window_terms":[]}' | Set-Content $Path -Encoding ASCII }
    else { '{"action_speed":"fast","mouse_speed":1.4,"typing_speed":1.2,"voice_muted":false,"custom_instructions":"","frame_pump_fps":30,"stream_fps":30,"stream_width":1366,"stream_quality":78,"stream_delta":true,"voice_chunk_seconds":1.5,"full_takeover":false,"accuracy_mode":"maximum"}' | Set-Content $Path -Encoding ASCII }
  }
}
$StopPath = Join-Path $Data 'STOP'
if (Test-Path $StopPath) { Remove-Item $StopPath -Force }
$Engine = Join-Path $Root 'engine\phoenixvision.py'
$Console = Join-Path $Root 'phoenix_console.py'
$EngineArgs = @('-3', $Engine, 'serve', '--backend', 'auto', '--host', '127.0.0.1', '--port', '8765', '--token-file', $TokenPath, '--audit', (Join-Path $Data 'audit.jsonl'), '--stop-file', $StopPath, '--privacy-file', (Join-Path $Data 'privacy.json'), '--settings-file', (Join-Path $Data 'settings.json'), '--browser-profile', (Join-Path $Data 'browser-profile'), '--pid-file', (Join-Path $Data 'phoenixvision.pid'))
Start-Process $Python -WindowStyle Hidden -ArgumentList $EngineArgs
Start-Sleep -Seconds 3
$ConsoleArgs = @('-3', $Console, '--host', '127.0.0.1', '--port', '8766', '--bridge', 'http://127.0.0.1:8765', '--token-file', $TokenPath)
Start-Process $Python -WindowStyle Hidden -ArgumentList $ConsoleArgs
Start-Sleep -Seconds 2
Start-Process 'http://127.0.0.1:8766'
Write-Host 'Phoenix Vision is running.'
Write-Host 'Console: http://127.0.0.1:8766'
