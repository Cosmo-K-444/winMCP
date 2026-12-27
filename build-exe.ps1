# Build the Windows exe with PyInstaller. Run on the Windows PC.
# Produces dist\winMCP.exe (single file, no console) and
# dist\mcp-auth-proxy.exe (pinned sigbit/mcp-auth-proxy, SHA-256
# verified here at build time; winMCP never downloads it at Start).
# The PC's only Python is uv-managed (3.14) with no pip, so build
# inside a uv venv. Requires: uv on PATH.
# Icon: assets\macmcp-icon.ico (Pulse app icon, shared with MacMCP).
# The secret-store backends are imported dynamically in secrets.py,
# so they are listed as hidden imports to make sure PyInstaller
# collects them.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "uv is required to build (it provides Python + pip). Install uv first."
    exit 1
}
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    uv venv .venv --python 3.14
}
uv pip install --python .venv\Scripts\python.exe pyinstaller pystray Pillow
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name "winMCP" `
    --icon "assets\macmcp-icon.ico" `
    --hidden-import tray_app.secrets_windows `
    --hidden-import tray_app.secrets_macos `
    --hidden-import tray_app.funnel `
    run-tray.pyw

# Pinned mcp-auth-proxy (Funnel module). Exact version and SHA-256;
# the build fails if the downloaded asset does not match.
$proxyVersion = "2.11.5"
$proxyAsset = "mcp-auth-proxy-windows-amd64.exe"
$proxySha256 = "7fdbed7e1fece8849102514b59aef78fb9111a2c1dd1eef4809dbfd23ee78665"
$proxyUrl = "https://github.com/sigbit/mcp-auth-proxy/releases/download/v$proxyVersion/$proxyAsset"
$proxyDest = Join-Path $PSScriptRoot "dist\mcp-auth-proxy.exe"
New-Item -ItemType Directory -Force -Path (Join-Path $PSScriptRoot "dist") | Out-Null
Write-Host "Downloading pinned mcp-auth-proxy $proxyVersion ..."
Invoke-WebRequest -Uri $proxyUrl -OutFile $proxyDest
$actual = (Get-FileHash -Algorithm SHA256 $proxyDest).Hash.ToLower()
if ($actual -ne $proxySha256) {
    Remove-Item $proxyDest -Force
    Write-Host "mcp-auth-proxy SHA-256 mismatch: got $actual, expected $proxySha256. Build failed."
    exit 1
}
Write-Host "mcp-auth-proxy $proxyVersion verified: $proxyDest"

Write-Host "Built: $PSScriptRoot\dist\winMCP.exe"
Write-Host "Smoke test: run it once - the tray icon should appear grey (servers OFF)."
