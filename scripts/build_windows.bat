@echo off
setlocal
echo Twisted Mirror portable Windows builder
set "BUILD_SCRIPT=%~dp0build_windows.ps1"
if not exist "%BUILD_SCRIPT%" (
    echo.
    echo BUILD FAILED: PowerShell builder not found: "%BUILD_SCRIPT%"
    echo.
    pause
    exit /b 1
)
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%BUILD_SCRIPT%" %*
set "BUILD_EXIT=%ERRORLEVEL%"
if not "%BUILD_EXIT%"=="0" (
    echo.
    echo BUILD FAILED with exit code %BUILD_EXIT%.
) else (
    echo.
    echo BUILD SUCCEEDED. See release\windows-x64\TwistedMirror.exe
)
echo.
pause
exit /b %BUILD_EXIT%
