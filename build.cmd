@echo off
setlocal
if not defined VSCMD_VER (
 for /f "usebackq tokens=*" %%a in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do call "%%a\Common7\Tools\VsDevCmd.bat" -arch=x64
)
if not defined VSCMD_VER exit /b 1
set "SRC=%~dp0native"
set "TMPBUILD=%TEMP%\rra_build_%RANDOM%_%RANDOM%"
mkdir "%TMPBUILD%" || exit /b 1
pushd "%TMPBUILD%"
for %%s in (easu rcas) do fxc /nologo /O3 /T cs_5_0 /E %%s /Fh %%s.h /Vn %%s "%SRC%\fsr.hlsl" || exit /b 1
cl /nologo /LD /MT /EHsc /std:c++17 /O2 /I. "%SRC%\fsr.cpp" d3d11.lib dxgi.lib ole32.lib windowscodecs.lib /link /OUT:rra_fsr.dll || exit /b 1
copy /Y rra_fsr.dll "%~dp0addon\rra_fsr.dll" >nul || exit /b 1
popd

