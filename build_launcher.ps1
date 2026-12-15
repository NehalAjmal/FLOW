# Builds beta\launcher\FLOW.exe (the testers' launcher) with Visual Studio.
# Run from the FLOW-restored folder:  powershell -ExecutionPolicy Bypass -File .\build_launcher.ps1
$ErrorActionPreference = 'Stop'
$root = Get-Location
if (-not (Test-Path beta\launcher\launcher.c)) { throw "Run this from the FLOW-restored folder." }
Copy-Item frontend\windows\runner\resources\app_icon.ico beta\launcher\icon.ico -Force
$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
$vcvars = Join-Path "$vs" "VC\Auxiliary\Build\vcvars64.bat"
if (-not $vs -or -not (Test-Path $vcvars)) { throw "Visual Studio C++ tools not found." }
$bat = Join-Path $env:TEMP "flow_build_launcher.bat"
@(
    "@echo off",
    "call `"$vcvars`" >nul || exit /b 1",
    "cd /d `"$root\beta\launcher`" || exit /b 1",
    "rc /nologo icon.rc || exit /b 1",
    "cl /nologo /O2 /DUNICODE /D_UNICODE launcher.c icon.res /Fe:FLOW.exe /link /SUBSYSTEM:WINDOWS ws2_32.lib shell32.lib user32.lib || exit /b 1",
    "del /q launcher.obj icon.res 2>nul"
) | Set-Content -Encoding ASCII $bat
cmd /c "`"$bat`""
if ($LASTEXITCODE -ne 0 -or -not (Test-Path beta\launcher\FLOW.exe)) { throw "Building FLOW.exe failed (see above)." }
Write-Host "Built beta\launcher\FLOW.exe" -ForegroundColor Green
 