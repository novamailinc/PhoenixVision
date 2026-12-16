param(
  [string]$InstallDir = "$env:USERPROFILE\PhoenixVision",
  [int]$Port = 8765,
  [switch]$StartNow,
  [switch]$InstallBrowser,
  [switch]$InstallDesktop
)

$ErrorActionPreference = 'Stop'
$PackageRoot = Split-Path -Parent $PSScriptRoot
$AppSource = Join-Path $PackageRoot 'app'
$WindowsSource = Join-Path $PackageRoot 'windows'
$DataDir = Join-Path $InstallDir 'data'
New-Item -ItemType Directory -Force -Path $InstallDir, $DataDir | Out-Null
Copy-Item -Force (Join-Path $AppSource 'phoenixvision.py') $InstallDir
Copy-Item -Force (Join-Path $AppSource 'phoenixruntime.py') $InstallDir
Copy-Item -Force (Join-Path $AppSource 'phoenixbrowser.py') $InstallDir
Copy-Item -Force (Join-Path $WindowsSource 'start.ps1') $InstallDir
Copy-Item -Force (Join-Path $WindowsSource 'stop.ps1') $InstallDir
Copy-Item -Force (Join-Path $WindowsSource 'status.ps1') $InstallDir
Copy-Item -Force (Join-Path $WindowsSource 'tray.ps1') $InstallDir
Copy-Item -Force (Join-Path $WindowsSource 'watchdog.ps1') $InstallDir

$TokenPath = Join-Path $DataDir 'token.txt'
if (-not (Test-Path $TokenPath)) {
  $Bytes = New-Object byte[] 32
  $Rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
  try { $Rng.GetBytes($Bytes) } finally { $Rng.Dispose() }
  $Token = [Convert]::ToBase64String($Bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
  Set-Content -Path $TokenPath -Value $Token -Encoding ASCII
}

$Config = [pscustomobject]@{
  port = $Port
  install_dir = $InstallDir
  installed_at = (Get-Date).ToString('o')
}
$Config | ConvertTo-Json | Set-Content -Path (Join-Path $DataDir 'config.json') -Encoding UTF8

$PrivacyPath = Join-Path $DataDir 'privacy.json'
if (-not (Test-Path $PrivacyPath)) {
  [pscustomobject]@{
    zones = @()
    blocked_window_terms = @()
  } | ConvertTo-Json | Set-Content -Path $PrivacyPath -Encoding UTF8
}

$SettingsPath = Join-Path $DataDir 'settings.json'
if (-not (Test-Path $SettingsPath)) {
  [pscustomobject]@{
    action_speed = 'balanced'
    mouse_speed = 1.0
    typing_speed = 1.0
    voice_muted = $false
    custom_instructions = ''
    frame_pump_fps = 12
    stream_fps = 15
    stream_width = 1280
    stream_quality = 72
    stream_delta = $true
    voice_chunk_seconds = 2.5
  } | ConvertTo-Json | Set-Content -Path $SettingsPath -Encoding UTF8
}
New-Item -ItemType Directory -Force -Path (Join-Path $DataDir 'browser-profile') | Out-Null

function New-PhoenixShortcut {
  param(
    [string]$ShortcutPath,
    [string]$ScriptName,
    [string]$Description
  )
  $Shell = New-Object -ComObject WScript.Shell
  $Shortcut = $Shell.CreateShortcut($ShortcutPath)
  $Shortcut.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
  $Shortcut.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$InstallDir\$ScriptName`""
  $Shortcut.WorkingDirectory = $InstallDir
  $Shortcut.WindowStyle = 7
  $Shortcut.Description = $Description
  $Shortcut.Save()
}

$Desktop = [Environment]::GetFolderPath('Desktop')
$Startup = [Environment]::GetFolderPath('Startup')
New-PhoenixShortcut (Join-Path $Desktop 'Start Phoenix Vision.lnk') 'start.ps1' 'Start Phoenix Vision'
New-PhoenixShortcut (Join-Path $Desktop 'Stop Phoenix Vision.lnk') 'stop.ps1' 'Stop Phoenix Vision'
New-PhoenixShortcut (Join-Path $Desktop 'Phoenix Vision Status.lnk') 'status.ps1' 'Show Phoenix Vision status'
New-PhoenixShortcut (Join-Path $Desktop 'Phoenix Vision Tray.lnk') 'tray.ps1' 'Show Phoenix Vision tray icon'
New-PhoenixShortcut (Join-Path $Startup 'Phoenix Vision.lnk') 'start.ps1' 'Start Phoenix Vision at sign in'
New-PhoenixShortcut (Join-Path $Startup 'Phoenix Vision Tray.lnk') 'tray.ps1' 'Show Phoenix Vision tray icon at sign in'
New-PhoenixShortcut (Join-Path $Startup 'Phoenix Vision Watchdog.lnk') 'watchdog.ps1' 'Restart Phoenix Vision if it stops'

$Python = Get-Command py -ErrorAction SilentlyContinue
if (-not $Python) { $Python = Get-Command python -ErrorAction SilentlyContinue }
if ($Python) {
  Write-Host "Python found at $($Python.Source)"
  & $Python.Source --version
  if ($InstallBrowser) {
    Write-Host 'Installing Playwright. The browser itself will use Edge or Chrome already on this PC.'
    & $Python.Source -m pip install --upgrade playwright
    if ($LASTEXITCODE -ne 0) {
      Write-Warning 'Playwright install did not complete. Desktop control can still work.'
    }
  } else {
    cmd.exe /c "`"$($Python.Source)`" -c ""import playwright; print('Playwright found')"" >nul 2>nul"
    if ($LASTEXITCODE -ne 0) {
      Write-Warning 'Playwright was not found. Run this installer with the browser option to add browser control.'
    }
  }
  if ($InstallDesktop) {
    Write-Host 'Installing PyAutoGUI and Pillow for desktop control and fast frames.'
    & $Python.Source -m pip install --upgrade pyautogui pillow
    if ($LASTEXITCODE -ne 0) {
      Write-Warning 'PyAutoGUI install did not complete. Native Windows desktop control remains available.'
    }
  } else {
    cmd.exe /c "`"$($Python.Source)`" -c ""import pyautogui, PIL; print('PyAutoGUI and Pillow found')"" >nul 2>nul"
    if ($LASTEXITCODE -ne 0) {
      Write-Warning 'PyAutoGUI or Pillow was not found. Run this installer with the desktop option to add them.'
    }
  }
  $Edge = Test-Path "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe"
  $Chrome = Test-Path "$env:ProgramFiles\Google\Chrome\Application\chrome.exe"
  Write-Host "Edge found: $Edge"
  Write-Host "Chrome found: $Chrome"
} else {
  Write-Warning 'Python was not found. Phoenix Vision needs Python 3.10 or later on this PC.'
}

Write-Host "Phoenix Vision installed in $InstallDir"
Write-Host 'Control starts disarmed. Phoenix cannot move the mouse or type until a session is armed.'
Write-Host 'Emergency stop keys are Ctrl plus Alt plus Shift plus Escape.'

if ($StartNow) {
  Start-Process powershell.exe -WindowStyle Minimized -ArgumentList @(
    '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$InstallDir\start.ps1`""
  )
  Write-Host 'Phoenix Vision start requested.'
}
