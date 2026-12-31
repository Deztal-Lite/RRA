@echo off
setlocal
if not defined VSCMD_VER (
 for /f "usebackq tokens=*" %%a in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do call "%%a\Common7\Tools\VsDevCmd.bat" -arch=x64
)
if not defined VSCMD_VER exit /b 1
set "TMPBUILD=%TEMP%\rra_temporal_%RANDOM%_%RANDOM%"
mkdir "%TMPBUILD%" || exit /b 1
pushd "%TMPBUILD%" || exit /b 1
cl /nologo /O2 /EHsc /std:c++17 /MT /utf-8 /I"%~dp0native\sdk" "%~dp0native\temporal.cpp" d3d12.lib dxgi.lib /Fe:rra_temporal.exe /link /DYNAMICBASE /NXCOMPAT
if errorlevel 1 (popd & exit /b 1)
copy /Y rra_temporal.exe "%~dp0addon\dx12\rra_temporal.exe" >nul || exit /b 1
popd
