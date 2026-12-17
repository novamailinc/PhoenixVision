# Shared helpers for the Phoenix Vision Windows scripts.
# The py launcher needs the version flag. A plain python.exe rejects
# that flag, so every script must resolve both parts together.

function Get-PhoenixPython {
  $Py = Get-Command py -ErrorAction SilentlyContinue
  if ($Py) { return @{ Exe = $Py.Source; Prefix = @('-3') } }
  $Python = Get-Command python -ErrorAction SilentlyContinue
  if ($Python) { return @{ Exe = $Python.Source; Prefix = @() } }
  return $null
}

function Install-PhoenixPython {
  Write-Host 'Python was not found. Installing Python with winget.'
  winget install --id Python.Python.3.12 --exact --silent --accept-package-agreements --accept-source-agreements
  $Found = Get-PhoenixPython
  if (-not $Found) { throw 'Python could not be installed automatically.' }
  return $Found
}

function Test-PhoenixDependencies($PythonInfo) {
  $Args = @($PythonInfo.Prefix) + @('-c', 'import pyautogui, PIL, playwright, websockets, sounddevice')
  & $PythonInfo.Exe @Args 2>$null | Out-Null
  return ($LASTEXITCODE -eq 0)
}

function Install-PhoenixDependencies($PythonInfo) {
  Write-Host 'Installing Phoenix Vision dependencies automatically.'
  $Args = @($PythonInfo.Prefix) + @('-m', 'pip', 'install', '--upgrade', 'pip', 'pyautogui', 'pillow', 'playwright', 'websockets', 'sounddevice')
  & $PythonInfo.Exe @Args
  if (-not (Test-PhoenixDependencies $PythonInfo)) {
    throw 'Dependency installation did not complete.'
  }
  Write-Host 'Dependencies ready.'
}

function Test-PhoenixHealth {
  try {
    $Health = Invoke-RestMethod -Uri 'http://127.0.0.1:8765/health' -TimeoutSec 2
    return [bool]$Health.ok
  } catch {
    return $false
  }
}

function Save-PhoenixPid($DataDir, $Name, $ProcessId) {
  Set-Content -Path (Join-Path $DataDir $Name) -Value $ProcessId -Encoding ASCII
}

function Test-PhoenixPidAlive($DataDir, $Name) {
  $Path = Join-Path $DataDir $Name
  if (-not (Test-Path $Path)) { return $false }
  try {
    $ProcessId = [int](Get-Content $Path -Raw)
    return [bool](Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)
  } catch {
    return $false
  }
}
