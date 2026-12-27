# Install winMCP on Windows. Run in an ELEVATED PowerShell
# (right-click PowerShell > Run as administrator) - C:\Program Files
# is admin-only.
#   1. Copies dist\winMCP.exe to C:\Program Files\winMCP\winMCP.exe
#   2. Copies dist\mcp-auth-proxy.exe (pinned sigbit/mcp-auth-proxy,
#      SHA-256 verified before copying) beside winMCP.exe.
#   3. Optionally enables autostart (tray app only, server stays OFF).
# Usage:
#   powershell -ExecutionPolicy Bypass -File .\install-windows.ps1
#   powershell -ExecutionPolicy Bypass -File .\install-windows.ps1 -Autostart
param([switch]$Autostart)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$exe = Join-Path $PSScriptRoot "dist\winMCP.exe"
if (-not (Test-Path $exe)) {
    Write-Host "dist\winMCP.exe not found - run .\build-exe.ps1 first."
    exit 1
}
$proxy = Join-Path $PSScriptRoot "dist\mcp-auth-proxy.exe"
$proxySha256 = "7fdbed7e1fece8849102514b59aef78fb9111a2c1dd1eef4809dbfd23ee78665"
if (-not (Test-Path $proxy)) {
    Write-Host "dist\mcp-auth-proxy.exe not found - run .\build-exe.ps1 first."
    exit 1
}
$actual = (Get-FileHash -Algorithm SHA256 $proxy).Hash.ToLower()
if ($actual -ne $proxySha256) {
    Write-Host "mcp-auth-proxy SHA-256 mismatch: got $actual, expected $proxySha256. Install stopped."
    exit 1
}
$destDir = "C:\Program Files\winMCP"
$dest = Join-Path $destDir "winMCP.exe"
New-Item -ItemType Directory -Force -Path $destDir | Out-Null
Copy-Item $exe $dest -Force
Write-Host "Installed: $dest"
Copy-Item $proxy (Join-Path $destDir "mcp-auth-proxy.exe") -Force
Write-Host "Installed: $destDir\mcp-auth-proxy.exe (pinned 2.11.5, SHA-256 verified)"

# Remove the stale autostart entry from the pre-rename tray ("MCP
# Tray" -> the venv pythonw). If it survives next to winMCP.lnk,
# both launch on every boot and fight over the server port.
$startup = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup"
foreach ($stale in @("MCP Tray.lnk", "MCP-Tray.lnk")) {
    $stalePath = Join-Path $startup $stale
    if (Test-Path $stalePath) {
        Remove-Item $stalePath -Force
        Write-Host "Removed stale autostart entry: $stale"
    }
}

if ($Autostart) {
    $lnk = Join-Path $startup "winMCP.lnk"
    $shell = New-Object -ComObject WScript.Shell
    $s = $shell.CreateShortcut($lnk)
    $s.TargetPath = $dest
    $s.WorkingDirectory = $destDir
    $s.Description = "winMCP - Windows-MCP launcher (server OFF by default)"
    $s.Save()
    Write-Host "Autostart enabled: $lnk"
    Write-Host "The tray app will start at login. The MCP server stays OFF until you turn it on from the tray."
} else {
    Write-Host "Autostart not enabled. Run the exe manually, or tick 'Autostart with login' in the tray menu."
}
Write-Host "First run: right-click the tray icon > Settings, enter your token, Save. Then Start server."
