@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"

rem Always use an isolated local database, even if .env has production settings.
set "DATABASE_URL="
set "ROUTEGUARD_SQLITE_PATH=%CD%\storage\local-site.sqlite3"
set "DJANGO_DEBUG=1"
set "DJANGO_ALLOWED_HOSTS=127.0.0.1,localhost"
set "DJANGO_CSRF_TRUSTED_ORIGINS=http://127.0.0.1:8000,http://localhost:8000"
if not exist "storage" mkdir "storage"

set "VENV_PY=%CD%\.venv\Scripts\python.exe"
if not exist "%VENV_PY%" (
    set "PYLAUNCH="
    py -3.11 --version >nul 2>&1
    if not errorlevel 1 set "PYLAUNCH=py -3.11"
    if not defined PYLAUNCH (
        py -3.12 --version >nul 2>&1
        if not errorlevel 1 set "PYLAUNCH=py -3.12"
    )
    if not defined PYLAUNCH (
        echo Python 3.11 or 3.12 is required. Install Python and run this file again.
        goto failed
    )
    echo Creating local Python environment...
    !PYLAUNCH! -m venv ".venv"
    if errorlevel 1 goto failed
)

echo Checking Python dependencies...
"%VENV_PY%" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto failed

where npm.cmd >nul 2>&1
if errorlevel 1 (
    echo Node.js and npm are required. Install Node.js 22 or newer and run this file again.
    goto failed
)
if not exist "frontend\node_modules\vite\bin\vite.js" (
    echo Installing frontend dependencies...
    call npm.cmd --prefix frontend ci
    if errorlevel 1 goto failed
)

echo Preparing isolated local database...
"%VENV_PY%" manage.py migrate --noinput
if errorlevel 1 goto failed
"%VENV_PY%" scripts\provision_local_access.py
if errorlevel 1 goto failed
"%VENV_PY%" manage.py check
if errorlevel 1 goto failed

echo Building the latest frontend...
call npm.cmd --prefix frontend run build
if errorlevel 1 goto failed

if "%MM_LOCAL_SETUP_ONLY%"=="1" (
    echo Local setup completed successfully.
    exit /b 0
)

echo Starting MedMarshrut at http://127.0.0.1:8000/
start "MedMarshrut local server" "%ComSpec%" /k ""%VENV_PY%" manage.py runserver 127.0.0.1:8000"
set /a WAIT_COUNT=0
:wait_for_server
curl.exe -fsS -o NUL http://127.0.0.1:8000/api/health/ >nul 2>&1
if not errorlevel 1 goto ready
set /a WAIT_COUNT+=1
if %WAIT_COUNT% GEQ 20 (
    echo Server did not start. Check the MedMarshrut local server window for the error.
    goto failed
)
timeout /t 1 /nobreak >nul
goto wait_for_server

:ready
start "" "http://127.0.0.1:8000/"
echo Browser opened. Close the MedMarshrut local server window to stop the site.
exit /b 0

:failed
echo Local start failed. See the error above.
pause
exit /b 1
