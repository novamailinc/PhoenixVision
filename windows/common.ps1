# Shared helpers for the Phoenix Vision Windows scripts.
# The py launcher needs the version flag. A plain python.exe rejects
# that flag, so every script must resolve both parts together.
#
# Component model: engine, console, tray and watchdog are separate
# processes. A pid file alone never proves identity because Windows
# reuses pids. Every saved pid carries a sidecar identity record with
# the process start time and a command line marker, and a pid is only
# trusted or stopped after both checks pass.
#
# Lifecycle model: a generation counter plus a STOP file guard the
# start and stop race. Stop raises the generation and writes STOP
# under a short file lock. A watchdog repair start carries the
# generation it observed, so a stop that lands after the watchdog
# decision makes that start abort instead of resurrecting the product.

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

function Test-PhoenixConsoleHealth {
  try {
    $Response = Invoke-WebRequest -Uri 'http://127.0.0.1:8766/' -TimeoutSec 2 -UseBasicParsing
    return ($Response.StatusCode -eq 200)
  } catch {
    return $false
  }
}

function Get-PhoenixPidMarker($Name) {
  switch ($Name) {
    'engine.pid' { return 'phoenixvision.py' }
    'phoenixvision.pid' { return 'phoenixvision.py' }
    'console.pid' { return 'phoenix_console.py' }
    'tray.pid' { return 'tray.ps1' }
    'watchdog.pid' { return 'watchdog.ps1' }
    default { return '' }
  }
}

function Get-PhoenixCommandLine($ProcessId) {
  try {
    $Row = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction Stop
    if ($Row) { return [string]$Row.CommandLine }
  } catch {}
  return $null
}

function Save-PhoenixPid($DataDir, $Name, $ProcessId, $Marker) {
  if (-not $Marker) { $Marker = Get-PhoenixPidMarker $Name }
  Set-Content -Path (Join-Path $DataDir $Name) -Value $ProcessId -Encoding ASCII
  $Started = ''
  $Process = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
  if ($Process) {
    try { $Started = $Process.StartTime.ToUniversalTime().ToString('o') } catch {}
  }
  $Identity = @{
    pid = [int]$ProcessId
    marker = [string]$Marker
    started_utc = $Started
  }
  $Identity | ConvertTo-Json | Set-Content -Path (Join-Path $DataDir "$Name.identity.json") -Encoding ASCII
}

function Remove-PhoenixPidFiles($DataDir, $Name) {
  Remove-Item (Join-Path $DataDir $Name) -Force -ErrorAction SilentlyContinue
  Remove-Item (Join-Path $DataDir "$Name.identity.json") -Force -ErrorAction SilentlyContinue
}

function Get-PhoenixVerifiedPid($DataDir, $Name) {
  $Path = Join-Path $DataDir $Name
  if (-not (Test-Path $Path)) { return 0 }
  $ProcessId = 0
  try { $ProcessId = [int]((Get-Content $Path -Raw).Trim()) } catch { return 0 }
  if ($ProcessId -le 0) { return 0 }
  $Process = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
  if (-not $Process) { return 0 }
  $Marker = Get-PhoenixPidMarker $Name
  $IdentityPath = Join-Path $DataDir "$Name.identity.json"
  $Identity = $null
  if (Test-Path $IdentityPath) {
    try { $Identity = Get-Content $IdentityPath -Raw | ConvertFrom-Json } catch { $Identity = $null }
  }
  if ($Identity) {
    if ([int]$Identity.pid -ne $ProcessId) { return 0 }
    if ($Identity.marker) { $Marker = [string]$Identity.marker }
    if ($Identity.started_utc) {
      try {
        $SavedStart = [DateTime]::Parse([string]$Identity.started_utc).ToUniversalTime()
        $LiveStart = $Process.StartTime.ToUniversalTime()
        if ([Math]::Abs(($LiveStart - $SavedStart).TotalSeconds) -gt 2) { return 0 }
      } catch { return 0 }
    }
  }
  if ($Marker) {
    $CommandLine = Get-PhoenixCommandLine $ProcessId
    if ($null -eq $CommandLine) {
      # Without a command line, only a sidecar start time match is
      # enough proof. A bare legacy pid file proves nothing.
      if (-not ($Identity -and $Identity.started_utc)) { return 0 }
    } elseif ($CommandLine -notlike "*$Marker*") {
      return 0
    }
  }
  return $ProcessId
}

function Test-PhoenixPidAlive($DataDir, $Name) {
  return ((Get-PhoenixVerifiedPid $DataDir $Name) -gt 0)
}

function Get-PhoenixComponentHealth($DataDir) {
  $EnginePid = Get-PhoenixVerifiedPid $DataDir 'engine.pid'
  if ($EnginePid -le 0) { $EnginePid = Get-PhoenixVerifiedPid $DataDir 'phoenixvision.pid' }
  $ConsolePid = Get-PhoenixVerifiedPid $DataDir 'console.pid'
  $TrayPid = Get-PhoenixVerifiedPid $DataDir 'tray.pid'
  $WatchdogPid = Get-PhoenixVerifiedPid $DataDir 'watchdog.pid'
  return [ordered]@{
    engine = @{ ok = [bool](Test-PhoenixHealth); pid = $EnginePid }
    console = @{ ok = [bool](Test-PhoenixConsoleHealth); pid = $ConsolePid }
    tray = @{ ok = [bool]($TrayPid -gt 0); pid = $TrayPid }
    watchdog = @{ ok = [bool]($WatchdogPid -gt 0); pid = $WatchdogPid }
  }
}

function Get-PhoenixGeneration($DataDir) {
  $Path = Join-Path $DataDir 'generation.txt'
  if (-not (Test-Path $Path)) { return 0 }
  try { return [int]((Get-Content $Path -Raw).Trim()) } catch { return 0 }
}

function Enter-PhoenixLifecycleLock($DataDir) {
  New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
  $LockPath = Join-Path $DataDir 'lifecycle.lock'
  $Deadline = (Get-Date).AddSeconds(30)
  while ($true) {
    try {
      return [System.IO.File]::Open($LockPath, [System.IO.FileMode]::OpenOrCreate,
        [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
    } catch {
      if ((Get-Date) -gt $Deadline) { throw 'Phoenix Vision lifecycle lock timed out.' }
      Start-Sleep -Milliseconds 100
    }
  }
}

function Exit-PhoenixLifecycleLock($Lock) {
  if ($Lock) { try { $Lock.Dispose() } catch {} }
}

# Claims a start. Returns the claimed generation, or a negative value
# when an expected generation no longer matches, which means a stop or
# another start landed after the caller decided to start.
function Claim-PhoenixStart($DataDir, $ExpectedGeneration) {
  $Lock = Enter-PhoenixLifecycleLock $DataDir
  try {
    $Current = Get-PhoenixGeneration $DataDir
    if ($ExpectedGeneration -ge 0 -and $Current -ne $ExpectedGeneration) { return -1 }
    $Claimed = $Current + 1
    Set-Content -Path (Join-Path $DataDir 'generation.txt') -Value $Claimed -Encoding ASCII
    Remove-Item (Join-Path $DataDir 'STOP') -Force -ErrorAction SilentlyContinue
    return $Claimed
  } finally {
    Exit-PhoenixLifecycleLock $Lock
  }
}

# Records a stop and returns its generation. The STOP file carries the
# generation so every watcher can tell a fresh stop from an old one.
function Write-PhoenixStop($DataDir) {
  $Lock = Enter-PhoenixLifecycleLock $DataDir
  try {
    $Generation = (Get-PhoenixGeneration $DataDir) + 1
    Set-Content -Path (Join-Path $DataDir 'generation.txt') -Value $Generation -Encoding ASCII
    $Stamp = (Get-Date).ToUniversalTime().ToString('o')
    Set-Content -Path (Join-Path $DataDir 'STOP') -Encoding ASCII `
      -Value @("generation=$Generation", "utc=$Stamp")
    return $Generation
  } finally {
    Exit-PhoenixLifecycleLock $Lock
  }
}

function Test-PhoenixGenerationCurrent($DataDir, $Generation) {
  if (Test-Path (Join-Path $DataDir 'STOP')) { return $false }
  return ((Get-PhoenixGeneration $DataDir) -eq $Generation)
}

# The tray tooltip field accepts at most 63 characters. Longer text
# throws inside the tick handler, so every tooltip passes through here.
function Limit-PhoenixTooltip($Text) {
  $Clean = ([string]$Text) -replace '\s+', ' '
  $Clean = $Clean.Trim()
  if ($Clean.Length -le 63) { return $Clean }
  return ($Clean.Substring(0, 60).TrimEnd() + '...')
}

function Copy-PhoenixProduct($From, $To) {
  New-Item -ItemType Directory -Force -Path $To | Out-Null
  $Excluded = @('tests', 'data', 'dist', '.github', '.pytest_cache', '__pycache__')
  Get-ChildItem -Force $From | Where-Object {
    $_.Name -notin $Excluded -and $_.Name -notlike 'PROOF_*.json'
  } | ForEach-Object { Copy-Item -Recurse -Force $_.FullName $To }
  Get-ChildItem -Recurse -Force $To -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
}

function Test-PhoenixInstallReady($Dir) {
  $Required = @(
    'engine\phoenixvision.py', 'phoenix_console.py', 'phoenix_vision_app.py',
    'version.json', 'windows\common.ps1', 'windows\start.ps1',
    'windows\stop.ps1', 'windows\status.ps1', 'windows\tray.ps1',
    'windows\watchdog.ps1', 'windows\repair.ps1', 'windows\install.ps1',
    'windows\uninstall.ps1', 'linux\common.sh', 'linux\start.sh',
    'linux\stop.sh', 'linux\status.sh', 'linux\tray.sh',
    'linux\watchdog.sh', 'linux\repair.sh', 'linux\install.sh',
    'linux\uninstall.sh'
  )
  $Missing = @()
  foreach ($Relative in $Required) {
    if (-not (Test-Path (Join-Path $Dir $Relative))) { $Missing += $Relative }
  }
  if ($Missing.Count -eq 0) {
    try {
      $Version = Get-Content (Join-Path $Dir 'version.json') -Raw | ConvertFrom-Json
      if (-not $Version.version) { $Missing += 'version.json version field' }
    } catch {
      $Missing += 'version.json readable json'
    }
  }
  return $Missing
}

function Test-PhoenixReparsePoint($Path) {
  $Item = Get-Item -Force $Path -ErrorAction SilentlyContinue
  if (-not $Item) { return $false }
  return [bool]($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint)
}

# Deletes one tree without ever following a link. A link child is
# removed as a link only, so its target outside the tree survives.
function Remove-PhoenixTreeSafely($Path) {
  if (-not (Test-Path $Path)) { return }
  if (Test-PhoenixReparsePoint $Path) {
    $Item = Get-Item -Force $Path
    if ($Item.PSIsContainer) { [System.IO.Directory]::Delete($Path, $false) }
    else { [System.IO.File]::Delete($Path) }
    return
  }
  foreach ($Child in (Get-ChildItem -Force $Path -ErrorAction SilentlyContinue)) {
    if (Test-PhoenixReparsePoint $Child.FullName) {
      if ($Child.PSIsContainer) { [System.IO.Directory]::Delete($Child.FullName, $false) }
      else { [System.IO.File]::Delete($Child.FullName) }
    } elseif ($Child.PSIsContainer) {
      Remove-PhoenixTreeSafely $Child.FullName
    } else {
      Remove-Item $Child.FullName -Force
    }
  }
  Remove-Item $Path -Force
}

# Swaps a verified staged tree into place. The old tree becomes the
# backup, the data folder moves across untouched, and files that the
# new version dropped cannot linger because the whole tree is replaced.
function Switch-PhoenixStagedInstall($StagingDir, $InstallDir, $BackupDir) {
  if (Test-PhoenixReparsePoint $InstallDir) {
    throw "Refusing to replace a linked install folder: $InstallDir"
  }
  if (Test-Path $BackupDir) { throw "Backup folder already exists: $BackupDir" }
  $HadInstall = Test-Path $InstallDir
  if ($HadInstall) { Move-Item $InstallDir $BackupDir }
  try {
    Move-Item $StagingDir $InstallDir
  } catch {
    if ($HadInstall -and -not (Test-Path $InstallDir)) { Move-Item $BackupDir $InstallDir }
    throw
  }
  if ($HadInstall) {
    $OldData = Join-Path $BackupDir 'data'
    $NewData = Join-Path $InstallDir 'data'
    if ((Test-Path $OldData) -and -not (Test-Path $NewData)) {
      Move-Item $OldData $NewData
    }
  }
}

# Restores the backup tree after a failed install or update. The data
# folder from the failed tree wins because it is the newest user data.
function Restore-PhoenixBackup($BackupDir, $InstallDir, $FailedDir) {
  if (-not (Test-Path $BackupDir)) { throw "Backup folder missing: $BackupDir" }
  if (Test-Path $FailedDir) { throw "Failed tree folder already exists: $FailedDir" }
  if (Test-Path $InstallDir) { Move-Item $InstallDir $FailedDir }
  try {
    Move-Item $BackupDir $InstallDir
  } catch {
    if (-not (Test-Path $InstallDir) -and (Test-Path $FailedDir)) {
      Move-Item $FailedDir $InstallDir
    }
    throw
  }
  $FailedData = Join-Path $FailedDir 'data'
  $RestoredData = Join-Path $InstallDir 'data'
  if (Test-Path $FailedData) {
    if (Test-Path $RestoredData) { Remove-PhoenixTreeSafely $RestoredData }
    Move-Item $FailedData $RestoredData
  }
  if (Test-Path $FailedDir) { Remove-PhoenixTreeSafely $FailedDir }
}
