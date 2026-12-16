$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Temp = Join-Path $env:TEMP 'PhoenixVisionUpdate'
$Zip = Join-Path $env:TEMP 'PhoenixVision.zip'
Invoke-WebRequest 'https://github.com/novamailinc/PhoenixVision/archive/refs/heads/main.zip' -OutFile $Zip
if (Test-Path $Temp) { Remove-Item $Temp -Recurse -Force }
Expand-Archive $Zip $Temp -Force
$Source = Get-ChildItem $Temp -Directory | Select-Object -First 1
Copy-Item -Recurse -Force (Join-Path $Source.FullName '*') $Root
& (Join-Path $Root 'windows\repair.ps1')
