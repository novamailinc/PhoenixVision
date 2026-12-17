param([switch]$NoStart)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'common.ps1')
$PythonInfo = Get-PhoenixPython
if (-not $PythonInfo) { $PythonInfo = Install-PhoenixPython }
Install-PhoenixDependencies $PythonInfo
if (-not $NoStart) { & (Join-Path $Root 'windows\start.ps1') }
