@echo off
setlocal
cd /d "%~dp0"
title Daily Expenses - Local GUI

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PY_EXE="
set "PY_ARGS="

python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "PY_EXE=python"
    goto :run
)

if exist "%LOCALAPPDATA%\Programs\Python\Python310\python.exe" (
    "%LOCALAPPDATA%\Programs\Python\Python310\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
    if not errorlevel 1 (
        set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
        goto :run
    )
)

py -3.10 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "PY_EXE=py"
    set "PY_ARGS=-3.10"
    goto :run
)

py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "PY_EXE=py"
    set "PY_ARGS=-3"
    goto :run
)

echo.
echo [ERROR] Python 3.10 or newer was not found on this computer.
echo Please install Python 3.10.11 and enable Add Python to PATH.
echo.
pause
exit /b 1

:run
chcp 65001 >nul
echo Starting Daily Expenses GUI...
if defined PY_ARGS (
    "%PY_EXE%" %PY_ARGS% app.py %*
) else (
    "%PY_EXE%" app.py %*
)
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] The app stopped with exit code %EXIT_CODE%.
    pause
)
endlocal
exit /b %EXIT_CODE%
