$ErrorActionPreference = 'Continue'
$InstallDir = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $InstallDir 'data'
$ConfigPath = Join-Path $DataDir 'config.json'
$Port = 8765
if (Test-Path $ConfigPath) {
  $Config = Get-Content $ConfigPath -Raw | ConvertFrom-Json
  if ($Config.port) { $Port = [int]$Config.port }
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$Notify = New-Object System.Windows.Forms.NotifyIcon
$Notify.Icon = [System.Drawing.SystemIcons]::Application
$Notify.Text = 'Phoenix Vision'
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
  $Notify.BalloonTipText = $Text
  $Notify.ShowBalloonTip(3500)
}
$OpenItem.Add_Click({ Start-Process 'http://127.0.0.1:8766' })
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
$StopItem.Add_Click({
  Start-Process powershell.exe -WindowStyle Minimized -ArgumentList @(
    '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$InstallDir\windows\stop.ps1`""
  )
})
$FolderItem.Add_Click({ Start-Process explorer.exe $InstallDir })
$ExitItem.Add_Click({
  $Notify.Visible = $false
  [System.Windows.Forms.Application]::Exit()
})
$Notify.Add_DoubleClick({ Start-Process 'http://127.0.0.1:8766' })

$script:LastState = ''
$Timer = New-Object System.Windows.Forms.Timer
$Timer.Interval = 2000
$Timer.Add_Tick({
  try {
    $Token = Get-PhoenixToken
    $Tray = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/controller/tray" `
      -Headers @{ Authorization = "Bearer $Token" } -TimeoutSec 2
    $Text = $Tray.tray.tooltip
    if (-not $Text) { $Text = "Phoenix Vision $($Tray.tray.state)" }
  } catch {
    $Text = 'Phoenix Vision stopped'
  }
  $StatusItem.Text = $Text
  $Notify.Text = $Text
  if ($Text -ne $script:LastState -and $script:LastState -ne '') {
    $Notify.BalloonTipTitle = 'Phoenix Vision'
    $Notify.BalloonTipText = $Text
    $Notify.ShowBalloonTip(2500)
  }
  $script:LastState = $Text
})
$Timer.Start()
[System.Windows.Forms.Application]::Run()
