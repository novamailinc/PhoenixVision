param([switch]$NoStart)
$ErrorActionPreference = 'Stop'
$Source = Split-Path -Parent $PSScriptRoot
$InstallDir = Join-Path $env:USERPROFILE 'PhoenixVision'
. (Join-Path $PSScriptRoot 'common.ps1')
$Stamp = Get-Date -Format 'yyyyMMddHHmmssfff'
$StagingDir = Join-Path $env:USERPROFILE "PhoenixVision.staging.$Stamp.$PID"
$BackupDir = Join-Path $env:USERPROFILE "PhoenixVision.backup.$Stamp.$PID"
$FailedDir = Join-Path $env:USERPROFILE "PhoenixVision.failed.$Stamp.$PID"
$Swapped = $false

function Test-PhoenixRuntimeReady {
  foreach ($Attempt in 1..30) {
    if ((Test-PhoenixHealth) -and (Test-PhoenixConsoleHealth)) { return $true }
    Start-Sleep -Seconds 1
  }
  return $false
}

try {
  if (Test-PhoenixReparsePoint $InstallDir) {
    throw "Refusing to install over a linked folder: $InstallDir"
  }
  if ($Source -eq $InstallDir) {
    $Missing = Test-PhoenixInstallReady $InstallDir
    if ($Missing.Count -gt 0) {
      throw "Installed tree is incomplete. Missing: $($Missing -join ', ')."
    }
    Write-Host 'Phoenix Vision is already installed in this folder. Tree verified complete.'
  } else {
    # Stage the whole product beside the install and verify the staged
    # tree before anything live is touched. The swap then replaces the
    # tree in one move, so files dropped by this version cannot linger
    # as stale leftovers the way an in place copy left them.
    if (Test-Path $StagingDir) { Remove-PhoenixTreeSafely $StagingDir }
    Copy-PhoenixProduct $Source $StagingDir
    $Missing = Test-PhoenixInstallReady $StagingDir
    if ($Missing.Count -gt 0) {
      throw "Staged install is incomplete, so nothing was changed. Missing: $($Missing -join ', ')."
    }
    Write-Host 'Staged install verified complete.'
    if (Test-Path $InstallDir) {
      $ExistingStop = Join-Path $InstallDir 'windows\stop.ps1'
      if ((Test-Path $ExistingStop) -and -not (Test-PhoenixReparsePoint $ExistingStop)) {
        & $ExistingStop
      }
    }
    Switch-PhoenixStagedInstall $StagingDir $InstallDir $BackupDir
    $Swapped = $true
    if (Test-Path $BackupDir) {
      Write-Host "Previous install kept at $BackupDir"
    }
    $Missing = Test-PhoenixInstallReady $InstallDir
    if ($Missing.Count -gt 0) {
      throw "Installed tree failed verification. Missing: $($Missing -join ', ')."
    }
  }

  $Desktop = [Environment]::GetFolderPath('Desktop')
  $Startup = [Environment]::GetFolderPath('Startup')
  $Shell = New-Object -ComObject WScript.Shell
  $Shortcuts = @(
    @{ Path = (Join-Path $Desktop 'Phoenix Vision.lnk'); Script = 'start.ps1'; Text = 'Phoenix Vision live computer control' },
    @{ Path = (Join-Path $Startup 'Phoenix Vision.lnk'); Script = 'start.ps1'; Text = 'Phoenix Vision live computer control' },
    @{ Path = (Join-Path $InstallDir 'Uninstall Phoenix Vision.lnk'); Script = 'uninstall.ps1'; Text = 'Remove Phoenix Vision shortcuts and stop it' }
  )
  foreach ($Item in $Shortcuts) {
    $Shortcut = $Shell.CreateShortcut($Item.Path)
    $Shortcut.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
    $Shortcut.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Minimized -File `"$InstallDir\windows\$($Item.Script)`""
    $Shortcut.WorkingDirectory = $InstallDir
    $Shortcut.Description = $Item.Text
    $Shortcut.Save()
  }
  Write-Host "Phoenix Vision installed in $InstallDir"
  if (-not $NoStart) {
    & (Join-Path $InstallDir 'windows\start.ps1')
    if (-not (Test-PhoenixRuntimeReady)) {
      throw 'Phoenix Vision installed but the engine and console did not both become healthy.'
    }
    $Health = Get-PhoenixComponentHealth (Join-Path $InstallDir 'data')
    foreach ($Name in @('engine', 'console', 'tray', 'watchdog')) {
      if ($Health[$Name].ok) { Write-Host "$Name ready." }
      else { Write-Host "$Name not ready yet. Run windows\repair.ps1 if it stays down." }
    }
  }
} catch {
  Write-Host "Install failed: $($_.Exception.Message)"
  if (Test-Path $StagingDir) { Remove-PhoenixTreeSafely $StagingDir }
  if ($Swapped -and (Test-Path $BackupDir)) {
    Write-Host "Restoring the previous install from $BackupDir"
    $CurrentStop = Join-Path $InstallDir 'windows\stop.ps1'
    if (Test-Path $CurrentStop) {
      try { & $CurrentStop } catch {}
    }
    Restore-PhoenixBackup $BackupDir $InstallDir $FailedDir
    Write-Host 'Previous install restored. Your data folder was carried across both ways.'
  }
  throw
}
