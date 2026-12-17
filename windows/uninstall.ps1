param(
  [switch]$RemoveFiles,
  [switch]$RemoveData
)
$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $PSScriptRoot
if ((Split-Path -Leaf $Root) -ne 'PhoenixVision') {
  throw "Refusing to uninstall from an unexpected folder: $Root"
}
& (Join-Path $Root 'windows\stop.ps1')
foreach ($Path in @(
    (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Phoenix Vision.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Startup')) 'Phoenix Vision.lnk'),
    (Join-Path $Root 'Uninstall Phoenix Vision.lnk'))) {
  if (Test-Path $Path) { Remove-Item $Path -Force }
}
if ($RemoveFiles) {
  Get-ChildItem -Force $Root | Where-Object {
    $RemoveData -or $_.Name -ne 'data'
  } | Remove-Item -Recurse -Force
  if ($RemoveData) {
    Remove-Item $Root -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host 'Phoenix Vision removed completely.'
  } else {
    Write-Host "Phoenix Vision program files removed. Your data stays in $Root\data."
  }
} else {
  Write-Host 'Phoenix Vision stopped. Shortcuts removed.'
  Write-Host "Files remain in $Root so no data is deleted without your approval."
  Write-Host 'Run uninstall.ps1 with the RemoveFiles switch to remove program files.'
}
