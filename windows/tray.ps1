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
$StartItem = $Menu.Items.Add('Start Phoenix Vision')
$StopItem = $Menu.Items.Add('Stop Phoenix Vision')
$FolderItem = $Menu.Items.Add('Open Phoenix Vision folder')
$ExitItem = $Menu.Items.Add('Exit tray icon')
$Notify.ContextMenuStrip = $Menu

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
$Notify.Add_DoubleClick({
  Start-Process powershell.exe -ArgumentList @(
    '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$InstallDir\windows\status.ps1`""
  )
})

$script:LastState = ''
$Timer = New-Object System.Windows.Forms.Timer
$Timer.Interval = 2000
$Timer.Add_Tick({
  try {
    $Token = (Get-Content (Join-Path $DataDir 'token.txt') -Raw).Trim()
    $State = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/state" `
      -Headers @{ Authorization = "Bearer $Token" } -TimeoutSec 2
    if ($State.armed) {
      $Text = "Phoenix Vision armed $($State.armed_scope)"
    } else {
      $Text = 'Phoenix Vision disarmed'
    }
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
