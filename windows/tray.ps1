$ErrorActionPreference = 'Continue'
$InstallDir = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $InstallDir 'data'
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
. (Join-Path $PSScriptRoot 'common.ps1')
$ConfigPath = Join-Path $DataDir 'config.json'
$Port = 8765
if (Test-Path $ConfigPath) {
  try {
    $Config = Get-Content $ConfigPath -Raw | ConvertFrom-Json
    if ($Config.port) { $Port = [int]$Config.port }
  } catch {}
}

# One tray only. A verified live tray pid that is not this process
# means the icon already exists.
$Existing = Get-PhoenixVerifiedPid $DataDir 'tray.pid'
if ($Existing -gt 0 -and $Existing -ne $PID) { return }
Save-PhoenixPid $DataDir 'tray.pid' $PID 'tray.ps1'

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$Notify = New-Object System.Windows.Forms.NotifyIcon
$Notify.Icon = [System.Drawing.SystemIcons]::Application
$Notify.Text = Limit-PhoenixTooltip 'Phoenix Vision starting'
$Notify.Visible = $true

$Menu = New-Object System.Windows.Forms.ContextMenuStrip
$StatusItem = $Menu.Items.Add('Status unknown')
$StatusItem.Enabled = $false
$OpenItem = $Menu.Items.Add('Open Phoenix Vision')
$FullAccessItem = $Menu.Items.Add('Give full access')
$EmergencyItem = $Menu.Items.Add('Emergency stop')
$UpdateItem = $Menu.Items.Add('Check for updates')
$StartItem = $Menu.Items.Add('Start Phoenix Vision')
$StopItem = $Menu.Items.Add('Stop Phoenix Vision')
$FolderItem = $Menu.Items.Add('Open Phoenix Vision folder')
$ExitItem = $Menu.Items.Add('Quit Phoenix Vision')
$Notify.ContextMenuStrip = $Menu

function Get-PhoenixToken {
  $TokenPath = Join-Path $DataDir 'token.txt'
  if (-not (Test-Path $TokenPath)) { return '' }
  return (Get-Content $TokenPath -Raw).Trim()
}
function Invoke-PhoenixPost($Path, $Body) {
  $Token = Get-PhoenixToken
  return Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$Port$Path" -Headers @{ Authorization = "Bearer $Token" } -ContentType 'application/json' -Body ($Body | ConvertTo-Json) -TimeoutSec 15
}
function Show-PhoenixBalloon($Text) {
  $Notify.BalloonTipTitle = 'Phoenix Vision'
  $Clean = ([string]$Text) -replace '\s+', ' '
  if ($Clean.Length -gt 200) { $Clean = $Clean.Substring(0, 197).TrimEnd() + '...' }
  $Notify.BalloonTipText = $Clean
  $Notify.ShowBalloonTip(3500)
}
function Open-PhoenixConsole {
  if (Test-PhoenixConsoleHealth) {
    Start-Process 'http://127.0.0.1:8766'
  } else {
    Show-PhoenixBalloon 'Phoenix Vision console is not running. Choose Start Phoenix Vision.'
  }
}
$OpenItem.Add_Click({ Open-PhoenixConsole })
$FullAccessItem.Add_Click({
  try {
    Invoke-PhoenixPost '/arm' @{ minutes = 120; scope = 'full'; full_takeover = $true; reason = 'Tray full access' } | Out-Null
    Show-PhoenixBalloon 'Phoenix Vision armed with full access.'
  } catch { Show-PhoenixBalloon 'Phoenix Vision could not arm. Open Phoenix Vision and try again.' }
})
$EmergencyItem.Add_Click({
  try {
    Invoke-PhoenixPost '/controller/interrupt' @{ reason = 'Tray emergency stop'; disarm = $true } | Out-Null
    Show-PhoenixBalloon 'Phoenix Vision stopped and disarmed.'
  } catch {
    try { Invoke-PhoenixPost '/disarm' @{ reason = 'Tray emergency stop' } | Out-Null } catch {}
    Show-PhoenixBalloon 'Phoenix Vision emergency stop sent.'
  }
})
$UpdateItem.Add_Click({
  try {
    $Result = Invoke-PhoenixPost '/controller/update_check' @{}
    if ($Result.update_available) {
      Show-PhoenixBalloon "Phoenix Vision $($Result.latest) is available. Installing needs your consent."
    } elseif ($Result.ok) {
      Show-PhoenixBalloon "Phoenix Vision $($Result.current) is current."
    } else {
      Show-PhoenixBalloon 'Phoenix Vision could not check for updates right now.'
    }
  } catch { Show-PhoenixBalloon 'Phoenix Vision could not check for updates right now.' }
})

$StartItem.Add_Click({
  Start-Process powershell.exe -WindowStyle Minimized -ArgumentList @(
    '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$InstallDir\windows\start.ps1`""
  )
})
# Stop ends the engine, console and watchdog but keeps this tray
# alive, so Start stays one click away. Quit below ends everything.
$StopItem.Add_Click({
  Start-Process powershell.exe -WindowStyle Minimized -ArgumentList @(
    '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
    "`"$InstallDir\windows\stop.ps1`"", '-KeepTray'
  )
  Show-PhoenixBalloon 'Phoenix Vision stopping. The tray icon stays for a quick start.'
})
$FolderItem.Add_Click({ Start-Process explorer.exe $InstallDir })
# Quit means the whole product quits, not just the icon. The stop
# script spares this tray pid and this process exits itself, so no
# engine, console or watchdog is left running behind a vanished icon.
$ExitItem.Add_Click({
  Start-Process powershell.exe -WindowStyle Hidden -ArgumentList @(
    '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
    "`"$InstallDir\windows\stop.ps1`"", '-ExceptPid', "$PID"
  )
  $Notify.Visible = $false
  $Notify.Dispose()
  [System.Windows.Forms.Application]::Exit()
})
$Notify.Add_DoubleClick({ Open-PhoenixConsole })

$script:LastState = ''
$Timer = New-Object System.Windows.Forms.Timer
$Timer.Interval = 2000
$Timer.Add_Tick({
  $EngineState = ''
  $EngineTooltip = ''
  try {
    $Token = Get-PhoenixToken
    $Tray = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/controller/tray" `
      -Headers @{ Authorization = "Bearer $Token" } -TimeoutSec 2
    $EngineState = [string]$Tray.tray.state
    $EngineTooltip = [string]$Tray.tray.tooltip
  } catch {}
  $ConsoleOk = Test-PhoenixConsoleHealth
  $WatchdogOk = Test-PhoenixPidAlive $DataDir 'watchdog.pid'
  $EngineOk = [bool]$EngineState
  $Parts = @()
  if ($EngineOk) { $Parts += "engine $EngineState" } else { $Parts += 'engine down' }
  if ($ConsoleOk) { $Parts += 'console ok' } else { $Parts += 'console down' }
  if ($WatchdogOk) { $Parts += 'watchdog ok' } else { $Parts += 'watchdog down' }
  $Text = 'Phoenix Vision ' + ($Parts -join ', ') + '.'
  if ($EngineTooltip -and $EngineOk -and $ConsoleOk -and $WatchdogOk) {
    $Text = $EngineTooltip
  }
  $StatusItem.Text = $Text
  $Notify.Text = Limit-PhoenixTooltip $Text
  $OpenItem.Enabled = $ConsoleOk
  $FullAccessItem.Enabled = $EngineOk
  $EmergencyItem.Enabled = $EngineOk
  $UpdateItem.Enabled = $EngineOk
  $StartItem.Enabled = (-not ($EngineOk -and $ConsoleOk -and $WatchdogOk))
  $StopItem.Enabled = ($EngineOk -or $ConsoleOk -or $WatchdogOk)
  # Balloons fire on component or arm state change only. Cursor label
  # churn inside the tooltip must never spam notifications.
  $Signature = "$EngineState|$ConsoleOk|$WatchdogOk"
  if ($Signature -ne $script:LastState -and $script:LastState -ne '') {
    Show-PhoenixBalloon $Text
  }
  $script:LastState = $Signature
})
$Timer.Start()
[System.Windows.Forms.Application]::Run()
$Timer.Stop()
$Notify.Visible = $false
$Notify.Dispose()
$Recorded = Get-PhoenixVerifiedPid $DataDir 'tray.pid'
if ($Recorded -eq $PID) { Remove-PhoenixPidFiles $DataDir 'tray.pid' }
