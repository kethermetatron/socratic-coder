@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul 2>&1

set "ROOT_DIR=%~dp0"
if "%ROOT_DIR:~-1%"=="\" set "ROOT_DIR=%ROOT_DIR:~0,-1%"
set "SOCRATIC_HOME=%ROOT_DIR%"
set "STREAMLIT_BROWSER_GATHER_USAGE_STATS=false"

echo ============================================================
echo   Socratic Coder - Deterministic Sandbox Socratic Coding Tutor
echo ============================================================
echo.

REM 1. Existing project virtual environment (strictly isolated)
if exist "%ROOT_DIR%\.venv\Scripts\python.exe" (
    echo [OK] Using isolated project virtual environment...
    "%ROOT_DIR%\.venv\Scripts\python.exe" -m socratic_coder.launcher %*
    goto :end
)

REM 2. First-run auto-bootstrap into local .venv
where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python 3.11+ was not found on PATH.
    echo Please install Python 3.11+ first.
    pause
    exit /b 1
)

echo [Setup] First run detected. Creating local .venv and installing dependencies...
python -m venv "%ROOT_DIR%\.venv"
if errorlevel 1 (
    echo [ERROR] Failed to create virtual environment.
    pause
    exit /b 1
)

"%ROOT_DIR%\.venv\Scripts\python.exe" -m pip install -e "%ROOT_DIR%"
if errorlevel 1 (
    echo [ERROR] Dependency installation failed. Check your network and retry.
    pause
    exit /b 1
)

echo [OK] Installation complete! Launching Socratic Coder...
"%ROOT_DIR%\.venv\Scripts\python.exe" -m socratic_coder.launcher %*

:end
if errorlevel 1 (
    echo.
    echo [Notice] Socratic Coder exited with an error. Press any key to close.
    pause
)
endlocal
