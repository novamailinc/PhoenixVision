param(
  [switch]$KeepTray,
  [int]$ExceptPid = 0
)
$ErrorActionPreference = 'Continue'
$InstallDir = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $InstallDir 'data'
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
. (Join-Path $PSScriptRoot 'common.ps1')

# Record the stop first and raise the generation under the lifecycle
# lock. A watchdog repair start that was decided before this moment
# carries the old generation and aborts instead of undoing the stop.
$Generation = Write-PhoenixStop $DataDir
Write-Host "Phoenix Vision stop recorded at generation $Generation."

$TokenPath = Join-Path $DataDir 'token.txt'
if (Test-Path $TokenPath) {
  $Token = (Get-Content $TokenPath -Raw).Trim()
  try {
    Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8765/stop' `
      -Headers @{ Authorization = "Bearer $Token" } `
      -ContentType 'application/json' `
      -Body '{"reason":"stop shortcut used"}' -TimeoutSec 5 | Out-Null
  } catch {}
}

# Watchdog goes first so it cannot repair anything mid stop. Only a
# pid whose identity record and command line both verify is stopped.
# An unverified pid may be an unrelated program after pid reuse, so
# its stale pid file is removed and the process is left alone.
foreach ($Name in @('watchdog.pid', 'console.pid', 'engine.pid', 'phoenixvision.pid', 'tray.pid')) {
  if ($Name -eq 'tray.pid' -and $KeepTray) { continue }
  $PidPath = Join-Path $DataDir $Name
  if (-not (Test-Path $PidPath)) { continue }
  $Verified = Get-PhoenixVerifiedPid $DataDir $Name
  if ($Verified -gt 0 -and $Verified -eq $ExceptPid) {
    Remove-PhoenixPidFiles $DataDir $Name
    continue
  }
  if ($Verified -gt 0) {
    Stop-Process -Id $Verified -Force -ErrorAction SilentlyContinue
    try { Wait-Process -Id $Verified -Timeout 5 -ErrorAction SilentlyContinue } catch {}
    if (Get-Process -Id $Verified -ErrorAction SilentlyContinue) {
      # Keep the pid record so status and uninstall can see that this
      # verified component is still alive instead of assuming success.
      Write-Host "Phoenix Vision component from $Name is still running as pid $Verified after the stop attempt."
      continue
    }
  } else {
    $Recorded = ''
    try { $Recorded = (Get-Content $PidPath -Raw).Trim() } catch {}
    $RecordedAlive = $false
    try { $RecordedAlive = [bool](Get-Process -Id ([int]$Recorded) -ErrorAction SilentlyContinue) } catch {}
    if ($Recorded -and $RecordedAlive) {
      Write-Host "Pid file $Name named process $Recorded without a verified Phoenix Vision identity, so that process was left alone."
    }
  }
  Remove-PhoenixPidFiles $DataDir $Name
}
if ($KeepTray) {
  Write-Host 'Phoenix Vision stopped and disarmed. The tray icon stays so you can start it again.'
} else {
  Write-Host 'Phoenix Vision stopped and disarmed.'
}
