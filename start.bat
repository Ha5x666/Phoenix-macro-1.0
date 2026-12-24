@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "APP_DIR=%~dp0"
set "VENV=%APP_DIR%.venv"
set "VPY=%VENV%\Scripts\python.exe"
set "VPYW=%VENV%\Scripts\pythonw.exe"
set "LOG_DIR=%APP_DIR%logs"
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" >nul 2>&1
set "BOOT_LOG=%LOG_DIR%\bootstrap.log"

echo ============================================================
echo   Phoenix Macro - launcher
echo ============================================================
echo.

set "PY_CMD="
if exist "%VPY%" (
    "%VPY%" -c "import sys" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=%VPY%"
)

if not defined PY_CMD (
    set "BASE_PY="
    py -3.12 -c "import sys" >nul 2>&1
    if not errorlevel 1 set "BASE_PY=py -3.12"
    if not defined BASE_PY (
        py -3 -c "import sys" >nul 2>&1
        if not errorlevel 1 set "BASE_PY=py -3"
    )
    if not defined BASE_PY (
        python -c "import sys" >nul 2>&1
        if not errorlevel 1 set "BASE_PY=python"
    )
    if not defined BASE_PY goto :no_python

    %BASE_PY% -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1
    if errorlevel 1 goto :bad_version

    echo [Phoenix] Creating virtual environment .venv ...
    >>"%BOOT_LOG%" echo === %DATE% %TIME% create venv ===
    if exist "%VENV%" (
        %BASE_PY% -m venv --clear "%VENV%" >>"%BOOT_LOG%" 2>&1
    ) else (
        %BASE_PY% -m venv "%VENV%" >>"%BOOT_LOG%" 2>&1
    )
    if errorlevel 1 goto :venv_failed
    if not exist "%VPY%" goto :venv_failed
    set "PY_CMD=%VPY%"
)

"%PY_CMD%" -c "import PySide6, cv2, numpy, mss, pynput, httpx" >nul 2>&1
if errorlevel 1 (
    echo [Phoenix] Installing dependencies. This may take a few minutes...
    echo [Phoenix] Installation log: "%BOOT_LOG%"
    >>"%BOOT_LOG%" echo === %DATE% %TIME% pip install ===
    "%PY_CMD%" -m pip install --upgrade pip >>"%BOOT_LOG%" 2>&1
    "%PY_CMD%" -m pip install -r "%APP_DIR%requirements.txt" >>"%BOOT_LOG%" 2>&1
    if errorlevel 1 goto :pip_failed
    "%PY_CMD%" -c "import PySide6, cv2, numpy, mss, pynput, httpx" >nul 2>&1
    if errorlevel 1 goto :pip_failed
)

echo [Phoenix] Starting the GUI...
if exist "%VPYW%" (
    start "" "%VPYW%" "%APP_DIR%run.py" %*
) else (
    start "" "%PY_CMD%" "%APP_DIR%run.py" %*
)
if errorlevel 1 goto :launch_failed
exit /b 0

:no_python
echo.
echo [ERROR] Python was not found.
echo Install Python 3.12+ from https://www.python.org/downloads/ and enable "Add Python to PATH".
echo Alternatively use the standalone dist\PhoenixMacro.exe (Python is not required).
echo.
pause
exit /b 1

:bad_version
echo.
echo [ERROR] Found Python older than 3.12.
echo Install Python 3.12 or newer: https://www.python.org/downloads/
echo.
pause
exit /b 1

:venv_failed
echo.
echo [ERROR] Could not create the virtual environment .venv.
echo Details: "%BOOT_LOG%"
echo Make sure the project directory is writable and try again.
echo.
pause
exit /b 1

:pip_failed
echo.
echo [ERROR] Could not install dependencies.
echo Details: "%BOOT_LOG%"
echo Check your internet connection and try again.
echo Manual install: "%PY_CMD%" -m pip install -r requirements.txt
echo.
pause
exit /b 1

:launch_failed
echo.
echo [ERROR] Could not start run.py.
echo Check logs\phoenix.log and logs\crash.log.
echo.
pause
exit /b 1
