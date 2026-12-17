$ErrorActionPreference = 'Stop'
$Source = Split-Path -Parent $PSScriptRoot
$InstallDir = Join-Path $env:USERPROFILE 'PhoenixVision'
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
Get-ChildItem -Force $Source | Where-Object { $_.Name -notin @('tests','__pycache__') } | ForEach-Object { Copy-Item -Recurse -Force $_.FullName $InstallDir }
Get-ChildItem -Recurse -Force $InstallDir -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force
$Desktop = [Environment]::GetFolderPath('Desktop')
$Startup = [Environment]::GetFolderPath('Startup')
$Shell = New-Object -ComObject WScript.Shell
foreach ($Target in @((Join-Path $Desktop 'Phoenix Vision.lnk'), (Join-Path $Startup 'Phoenix Vision.lnk'))) {
  $Shortcut = $Shell.CreateShortcut($Target)
  $Shortcut.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
  $Shortcut.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Minimized -File `"$InstallDir\windows\start.ps1`""
  $Shortcut.WorkingDirectory = $InstallDir
  $Shortcut.Description = 'Phoenix Vision live computer control'
  $Shortcut.Save()
}
Write-Host "Phoenix Vision installed in $InstallDir"
& (Join-Path $InstallDir 'windows\start.ps1')
