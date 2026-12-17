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

$Temp = Join-Path $env:TEMP 'PhoenixVisionUpdate'
if (Test-Path $Temp) { Remove-Item $Temp -Recurse -Force }
Expand-Archive $ZipPath $Temp -Force
$EngineFile = Get-ChildItem $Temp -Recurse -Filter 'phoenixvision.py' |
  Where-Object { $_.Directory.Name -eq 'engine' } | Select-Object -First 1
if (-not $EngineFile) { throw 'Update file does not contain a Phoenix Vision engine. Nothing changed.' }
$Source = Split-Path -Parent $EngineFile.Directory.FullName

function Copy-PhoenixProduct($From, $To) {
  New-Item -ItemType Directory -Force -Path $To | Out-Null
  $Excluded = @('tests', 'data', 'dist', '.github', '.pytest_cache', '__pycache__')
  Get-ChildItem -Force $From | Where-Object {
    $_.Name -notin $Excluded -and $_.Name -notlike 'PROOF_*.json'
  } | ForEach-Object { Copy-Item -Recurse -Force $_.FullName $To }
  Get-ChildItem -Recurse -Force $To -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
}

$Stamp = Get-Date -Format 'yyyyMMddHHmmss'
$BackupDir = Join-Path (Split-Path -Parent $Root) "PhoenixVision.backup.$Stamp"
try {
  & (Join-Path $Root 'windows\stop.ps1')
  Copy-PhoenixProduct $Root $BackupDir
  Write-Host "Previous install backed up to $BackupDir"
  Copy-PhoenixProduct $Source $Root
  & (Join-Path $Root 'windows\start.ps1') -NoBrowser
  if (-not (Test-PhoenixHealth)) { throw 'Updated Phoenix Vision did not become healthy.' }
  Write-Host 'Phoenix Vision updated and running disarmed.'
  Write-Host "Rollback copy kept at $BackupDir"
} catch {
  Write-Host "Update failed: $($_.Exception.Message)"
  if (Test-Path $BackupDir) {
    Write-Host "Rolling back from $BackupDir"
    & (Join-Path $Root 'windows\stop.ps1')
    Copy-PhoenixProduct $BackupDir $Root
    & (Join-Path $Root 'windows\start.ps1') -NoBrowser
    Write-Host 'Rollback complete. Your data folder was not touched.'
  }
  throw
}
