@echo off
setlocal
set "PROJECT_ROOT=%~dp0.."
set "RUNTIME_PYTHON=%PROJECT_ROOT%\.venv\Scripts\python.exe"

if not exist "%RUNTIME_PYTHON%" (
    py -3 -m venv "%PROJECT_ROOT%\.venv" || exit /b 1
    "%RUNTIME_PYTHON%" -m pip install --upgrade pip || exit /b 1
    "%RUNTIME_PYTHON%" -m pip install -r "%PROJECT_ROOT%\requirements.txt" || exit /b 1
)

"%RUNTIME_PYTHON%" "%PROJECT_ROOT%\run_twisted_mirror.py" %*
exit /b %ERRORLEVEL%
