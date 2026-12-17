param([switch]$NoStart)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $Root 'data'
. (Join-Path $PSScriptRoot 'common.ps1')
$PythonInfo = Get-PhoenixPython
if (-not $PythonInfo) { $PythonInfo = Install-PhoenixPython }
Install-PhoenixDependencies $PythonInfo
if ($NoStart) {
  Write-Host 'Phoenix Vision dependencies repaired. Start was skipped by request.'
  return
}
# Start repairs each missing component on its own, so repair covers a
# dead console, tray or watchdog even while the engine stays healthy.
& (Join-Path $Root 'windows\start.ps1') -NoBrowser
$Health = Get-PhoenixComponentHealth $DataDir
$Failed = @()
foreach ($Name in @('engine', 'console', 'tray', 'watchdog')) {
  if ($Health[$Name].ok) {
    Write-Host "$Name ok."
  } else {
    Write-Host "$Name still down."
    $Failed += $Name
  }
}
if ($Failed.Count -gt 0) {
  throw "Phoenix Vision repair finished with components still down: $($Failed -join ', ')."
}
Write-Host 'Phoenix Vision repaired. Every component is healthy.'
