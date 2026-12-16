$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $PSScriptRoot
& (Join-Path $Root 'windows\stop.ps1')
foreach ($Path in @((Join-Path ([Environment]::GetFolderPath('Desktop')) 'Phoenix Vision.lnk'), (Join-Path ([Environment]::GetFolderPath('Startup')) 'Phoenix Vision.lnk'))) {
  if (Test-Path $Path) { Remove-Item $Path -Force }
}
Write-Host 'Phoenix Vision stopped. Shortcuts removed.'
Write-Host "Files remain in $Root so no data is deleted without Zenas approval."
