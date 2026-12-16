param(
  [Parameter(Mandatory=$true)][string]$Hostname,
  [string]$TunnelToken = ''
)
$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $PSScriptRoot
$Data = Join-Path $Root 'data'
New-Item -ItemType Directory -Force -Path $Data | Out-Null
$Cloudflared = (Get-Command cloudflared -ErrorAction SilentlyContinue).Source
if (-not $Cloudflared) {
  Write-Host 'Installing Cloudflare Tunnel automatically.'
  winget install --id Cloudflare.cloudflared --exact --silent --accept-package-agreements --accept-source-agreements
  $Cloudflared = (Get-Command cloudflared -ErrorAction SilentlyContinue).Source
}
if (-not $Cloudflared) { throw 'cloudflared could not be installed automatically.' }
$Hostname | Set-Content (Join-Path $Data 'cloudflare-hostname.txt') -Encoding ASCII
if ($TunnelToken) {
  & $Cloudflared service install $TunnelToken
  Write-Host "Phoenix Vision Cloudflare Tunnel service installed for $Hostname"
  Write-Host 'Cloudflare Access must gate this hostname before use.'
} else {
  Write-Host "Hostname saved: $Hostname"
  Write-Host 'Create the tunnel in Cloudflare, point it to http://127.0.0.1:8766, gate it with Cloudflare Access, then run this script again with the tunnel token through secure entry.'
}
