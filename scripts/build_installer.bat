@echo off
setlocal
echo Twisted Mirror offline Windows setup builder
set "BUILD_SCRIPT=%~dp0build_installer.ps1"
if not exist "%BUILD_SCRIPT%" (
    echo BUILD FAILED: "%BUILD_SCRIPT%" not found.
    pause
    exit /b 1
)
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%BUILD_SCRIPT%" %*
set "BUILD_EXIT=%ERRORLEVEL%"
if not "%BUILD_EXIT%"=="0" (
    echo BUILD FAILED with exit code %BUILD_EXIT%.
) else (
    echo BUILD SUCCEEDED. See release\windows-x64 for the versioned Setup executable.
)
pause
exit /b %BUILD_EXIT%
