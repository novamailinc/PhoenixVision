param([switch]$NoStart)
$ErrorActionPreference = 'Stop'
$Source = Split-Path -Parent $PSScriptRoot
$InstallDir = Join-Path $env:USERPROFILE 'PhoenixVision'
$BackupDir = $null

function Copy-PhoenixProduct($From, $To) {
  New-Item -ItemType Directory -Force -Path $To | Out-Null
  $Excluded = @('tests', 'data', 'dist', '.github', '.pytest_cache', '__pycache__')
  Get-ChildItem -Force $From | Where-Object {
    $_.Name -notin $Excluded -and $_.Name -notlike 'PROOF_*.json'
  } | ForEach-Object { Copy-Item -Recurse -Force $_.FullName $To }
  Get-ChildItem -Recurse -Force $To -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
}

try {
  if ((Test-Path $InstallDir) -and ($Source -ne $InstallDir)) {
    $ExistingStop = Join-Path $InstallDir 'windows\stop.ps1'
    if (Test-Path $ExistingStop) { & $ExistingStop }
    $Stamp = Get-Date -Format 'yyyyMMddHHmmss'
    $BackupDir = Join-Path $env:USERPROFILE "PhoenixVision.backup.$Stamp"
    Copy-PhoenixProduct $InstallDir $BackupDir
    Write-Host "Previous install backed up to $BackupDir"
  }
  if ($Source -ne $InstallDir) { Copy-PhoenixProduct $Source $InstallDir }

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
  if (-not $NoStart) { & (Join-Path $InstallDir 'windows\start.ps1') }
} catch {
  Write-Host "Install failed: $($_.Exception.Message)"
  if ($BackupDir -and (Test-Path $BackupDir)) {
    Write-Host "Restoring the previous install from $BackupDir"
    Copy-PhoenixProduct $BackupDir $InstallDir
    Write-Host 'Previous install restored. Your data folder was not touched.'
  }
  throw
}
