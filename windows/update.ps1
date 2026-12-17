param(
  [string]$ZipPath = '',
  [string]$ExpectedSha256 = ''
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'common.ps1')

if (-not $ZipPath) {
  # Data protection. An update never downloads a whole repository
  # archive on its own. Download only the one PhoenixVision.zip file
  # Phoenix sends, then pass its path to this script.
  $VersionPath = Join-Path $Root 'version.json'
  if (Test-Path $VersionPath) {
    $Version = Get-Content $VersionPath -Raw | ConvertFrom-Json
    Write-Host "Installed version: $($Version.version)"
  }
  Write-Host 'No update file given, so nothing was downloaded and nothing changed.'
  Write-Host 'Usage: update.ps1 -ZipPath C:\path\to\PhoenixVision.zip'
  return
}
if (-not (Test-Path $ZipPath)) { throw "Update file not found: $ZipPath" }
if ($ExpectedSha256) {
  $Actual = (Get-FileHash $ZipPath -Algorithm SHA256).Hash.ToLower()
  if ($Actual -ne $ExpectedSha256.ToLower()) {
    throw "Update file hash mismatch. Expected $ExpectedSha256 but got $Actual. Nothing changed."
  }
  Write-Host 'Update file hash verified.'
}
if (Test-PhoenixReparsePoint $Root) {
  throw "Refusing to update a linked install folder: $Root"
}

$Temp = Join-Path $env:TEMP 'PhoenixVisionUpdate'
if (Test-Path $Temp) { Remove-PhoenixTreeSafely $Temp }
Expand-Archive $ZipPath $Temp -Force
$EngineFile = Get-ChildItem $Temp -Recurse -Filter 'phoenixvision.py' |
  Where-Object { $_.Directory.Name -eq 'engine' } | Select-Object -First 1
if (-not $EngineFile) { throw 'Update file does not contain a Phoenix Vision engine. Nothing changed.' }
$Source = Split-Path -Parent $EngineFile.Directory.FullName

$Stamp = Get-Date -Format 'yyyyMMddHHmmssfff'
$ParentDir = Split-Path -Parent $Root
$StagingDir = Join-Path $ParentDir "PhoenixVision.staging.$Stamp.$PID"
$BackupDir = Join-Path $ParentDir "PhoenixVision.backup.$Stamp.$PID"
$FailedDir = Join-Path $ParentDir "PhoenixVision.failed.$Stamp.$PID"
$Swapped = $false
try {
  # Stage and verify the new tree beside the install before the live
  # tree is touched. The swap replaces the whole tree, so files the
  # new version dropped cannot survive as stale leftovers.
  if (Test-Path $StagingDir) { Remove-PhoenixTreeSafely $StagingDir }
  Copy-PhoenixProduct $Source $StagingDir
  $Missing = Test-PhoenixInstallReady $StagingDir
  if ($Missing.Count -gt 0) {
    throw "Update package is incomplete, so nothing was changed. Missing: $($Missing -join ', ')."
  }
  Write-Host 'Staged update verified complete.'
  & (Join-Path $Root 'windows\stop.ps1')
  Switch-PhoenixStagedInstall $StagingDir $Root $BackupDir
  $Swapped = $true
  Write-Host "Previous install kept at $BackupDir"
  & (Join-Path $Root 'windows\start.ps1') -NoBrowser
  $Ready = $false
  foreach ($Attempt in 1..30) {
    if ((Test-PhoenixHealth) -and (Test-PhoenixConsoleHealth)) { $Ready = $true; break }
    Start-Sleep -Seconds 1
  }
  if (-not $Ready) {
    throw 'Updated Phoenix Vision did not become healthy on both engine and console.'
  }
  Write-Host 'Phoenix Vision updated and running disarmed.'
  Write-Host "Rollback copy kept at $BackupDir"
} catch {
  Write-Host "Update failed: $($_.Exception.Message)"
  if (Test-Path $StagingDir) { Remove-PhoenixTreeSafely $StagingDir }
  if ($Swapped -and (Test-Path $BackupDir)) {
    Write-Host "Rolling back from $BackupDir"
    $CurrentStop = Join-Path $Root 'windows\stop.ps1'
    if (Test-Path $CurrentStop) {
      try { & $CurrentStop } catch {}
    }
    Restore-PhoenixBackup $BackupDir $Root $FailedDir
    & (Join-Path $Root 'windows\start.ps1') -NoBrowser
    Write-Host 'Rollback complete. Your data folder was carried across both ways.'
  }
  throw
} finally {
  if (Test-Path $Temp) { Remove-PhoenixTreeSafely $Temp }
}
