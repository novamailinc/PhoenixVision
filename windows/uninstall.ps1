param(
  [switch]$RemoveFiles,
  [switch]$RemoveData
)
$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $PSScriptRoot
if ((Split-Path -Leaf $Root) -ne 'PhoenixVision') {
  throw "Refusing to uninstall from an unexpected folder: $Root"
}
# Link guard. If the install folder itself is a junction or symlink,
# recursive removal would delete the target tree somewhere else on
# disk. Refuse before running or deleting anything inside it.
if (Test-Path $Root) {
  $RootItem = Get-Item -Force $Root
  if ($RootItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
    throw "Refusing to uninstall through a linked folder: $Root. Remove the link itself by hand if that is what you want."
  }
}
foreach ($ScriptName in @('common.ps1', 'stop.ps1')) {
  $ScriptPath = Join-Path $PSScriptRoot $ScriptName
  if (Test-Path $ScriptPath) {
    $ScriptItem = Get-Item -Force $ScriptPath
    if ($ScriptItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
      throw "Refusing to run a linked script during uninstall: $ScriptPath"
    }
  }
}
. (Join-Path $PSScriptRoot 'common.ps1')
$DataDir = Join-Path $Root 'data'

& (Join-Path $Root 'windows\stop.ps1')
# Removal waits until every identity verified component is gone, so
# no running process holds files or recreates them mid removal.
foreach ($Name in @('watchdog.pid', 'tray.pid', 'console.pid', 'engine.pid', 'phoenixvision.pid')) {
  $Verified = Get-PhoenixVerifiedPid $DataDir $Name
  if ($Verified -gt 0) {
    throw "Phoenix Vision component from $Name is still running as pid $Verified, so removal stopped. Stop Phoenix Vision and run uninstall again."
  }
}
foreach ($Path in @(
    (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Phoenix Vision.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Startup')) 'Phoenix Vision.lnk'),
    (Join-Path $Root 'Uninstall Phoenix Vision.lnk'))) {
  if (Test-Path $Path) { Remove-Item $Path -Force }
}
if ($RemoveFiles) {
  foreach ($Child in (Get-ChildItem -Force $Root)) {
    if ($Child.Name -eq 'data' -and -not $RemoveData) { continue }
    # A linked child is removed as a link only. Its target outside
    # the install folder is never followed or deleted.
    Remove-PhoenixTreeSafely $Child.FullName
  }
  if ($RemoveData) {
    if ((Get-ChildItem -Force $Root | Measure-Object).Count -eq 0) {
      Remove-Item $Root -Force
    }
    Write-Host 'Phoenix Vision removed completely.'
  } else {
    Write-Host "Phoenix Vision program files removed. Your data stays in $Root\data."
  }
} else {
  Write-Host 'Phoenix Vision stopped. Shortcuts removed.'
  Write-Host "Files remain in $Root so no data is deleted without your approval."
  Write-Host 'Run uninstall.ps1 with the RemoveFiles switch to remove program files.'
}
