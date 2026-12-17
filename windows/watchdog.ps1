$ErrorActionPreference = 'Continue'
$InstallDir = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $InstallDir 'data'
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
$LogPath = Join-Path $DataDir 'watchdog.log'
$StopPath = Join-Path $DataDir 'STOP'
. (Join-Path $PSScriptRoot 'common.ps1')

# One watchdog only. A verified live watchdog pid that is not this
# process means another instance already owns the job.
$Existing = Get-PhoenixVerifiedPid $DataDir 'watchdog.pid'
if ($Existing -gt 0 -and $Existing -ne $PID) { return }
Save-PhoenixPid $DataDir 'watchdog.pid' $PID 'watchdog.ps1'

if ((Test-Path $LogPath) -and ((Get-Item $LogPath).Length -gt 1048576)) {
  $Tail = Get-Content $LogPath -Tail 500
  Set-Content -Path $LogPath -Value $Tail -Encoding ASCII
}

function Wait-WatchdogInterval($Seconds) {
  foreach ($Step in 1..$Seconds) {
    if (Test-Path $StopPath) { return $false }
    Start-Sleep -Seconds 1
  }
  return (-not (Test-Path $StopPath))
}

$Backoff = 5
while ($true) {
  if (Test-Path $StopPath) { break }
  $Generation = Get-PhoenixGeneration $DataDir
  $Health = Get-PhoenixComponentHealth $DataDir
  $Down = @()
  if (-not $Health.engine.ok) { $Down += 'engine' }
  if (-not $Health.console.ok) { $Down += 'console' }
  if (-not $Health.tray.ok) { $Down += 'tray' }
  if ($Down.Count -eq 0) {
    $Backoff = 5
    if (-not (Wait-WatchdogInterval 5)) { break }
    continue
  }
  $Stamp = (Get-Date).ToString('o')
  $DownText = $Down -join ', '
  Add-Content -Path $LogPath -Value "$Stamp Phoenix Vision component down: $DownText. Repair requested at generation $Generation. Next check in $Backoff seconds."
  # The expected generation pins this repair to the state just
  # observed. A stop after this point raises the generation and the
  # repair start aborts rather than resurrecting the product.
  Start-Process powershell.exe -WindowStyle Minimized -ArgumentList @(
    '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
    "`"$InstallDir\windows\start.ps1`"", '-NoBrowser', '-NoWatchdog',
    '-ExpectedGeneration', "$Generation"
  ) | Out-Null
  if (-not (Wait-WatchdogInterval $Backoff)) { break }
  $Health = Get-PhoenixComponentHealth $DataDir
  if ($Health.engine.ok -and $Health.console.ok -and $Health.tray.ok) {
    $Backoff = 5
  } else {
    $Backoff = [Math]::Min(60, $Backoff * 2)
  }
}

# Leaving because a stop landed. Remove the pid record only when it
# still names this process, so a newer watchdog keeps its record.
$Recorded = Get-PhoenixVerifiedPid $DataDir 'watchdog.pid'
if ($Recorded -eq $PID) { Remove-PhoenixPidFiles $DataDir 'watchdog.pid' }
