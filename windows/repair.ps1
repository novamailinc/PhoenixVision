$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $PSScriptRoot
$Python = (Get-Command py -ErrorAction SilentlyContinue).Source
if (-not $Python) { $Python = (Get-Command python -ErrorAction SilentlyContinue).Source }
if (-not $Python) {
  winget install --id Python.Python.3.12 --exact --silent --accept-package-agreements --accept-source-agreements
  $Python = (Get-Command py -ErrorAction SilentlyContinue).Source
}
if (-not $Python) { throw 'Python repair failed.' }
& $Python -3 -m pip install --upgrade pip pyautogui pillow playwright
cmd.exe /c "`"$Python`" -3 -c ""import pyautogui, PIL, playwright; print('Phoenix Vision dependencies repaired')"""
if ($LASTEXITCODE -ne 0) { throw 'Dependency repair failed.' }
& (Join-Path $Root 'windows\start.ps1')
