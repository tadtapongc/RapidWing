@echo off
setlocal enabledelayedexpansion

title RapidWing Studio - Rapidamente Formula Student

echo ======================================================================
echo    RapidWing Studio - Rapidamente Formula Student
echo ======================================================================
echo.

:: Ensure working directory is the script's directory
cd /d "%~dp0"

:: Set PYTHONPATH so src/ and sibling RapidFOAM/src are discovered cleanly
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"
if exist "%~dp0..\RapidFOAM\src" (
    set "PYTHONPATH=%~dp0..\RapidFOAM\src;%PYTHONPATH%"
)

:: Check for Python
where python >nul 2>nul
if %ERRORLEVEL% neq 0 (
    echo [ERROR] Python is not found in PATH!
    echo Please install Python 3.10+ from https://www.python.org/
    echo Make sure to check "Add Python to PATH" during installation.
    pause
    exit /b 1
)

:: Virtual environment directory
set "VENV_DIR=%~dp0.venv"

if not exist "%VENV_DIR%\Scripts\activate.bat" (
    echo [*] Creating virtual environment in .venv...
    python -m venv "%VENV_DIR%"
    if %ERRORLEVEL% neq 0 (
        echo [ERROR] Failed to create virtual environment.
        pause
        exit /b 1
    )
)

:: Activate virtualenv
call "%VENV_DIR%\Scripts\activate.bat"

:: Check and install dependencies if missing
python -c "import numpy, scipy, fastapi, uvicorn, paramiko" >nul 2>nul
if %ERRORLEVEL% neq 0 (
    echo [*] Installing RapidWing web dependencies...
    if exist "%~dp0..\RapidFOAM\pyproject.toml" (
        pip install -e "%~dp0..\RapidFOAM"
    )
    pip install -e ".[web]"
    if %ERRORLEVEL% neq 0 (
        echo [ERROR] Failed to install dependencies.
        pause
        exit /b 1
    )
)

echo.
echo [*] Starting RapidWing Studio Web Server...
echo [*] Browser will open automatically at http://127.0.0.1:8001
echo.

python -m rapidwing.web.app %*

if %ERRORLEVEL% neq 0 (
    echo.
    echo [ERROR] Server exited with error code %ERRORLEVEL%.
    pause
)
