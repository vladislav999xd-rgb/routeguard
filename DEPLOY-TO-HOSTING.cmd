@echo off
setlocal
title MedMarshrut - private release preparation
if "%ROUTEGUARD_DEPLOY_VALIDATE_ONLY%"=="1" exit /b 0
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\deploy_via_ssh.ps1"
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" (
  echo Private release preparation failed.
) else (
  echo Private release prepared. Live site unchanged.
)
pause
exit /b %RESULT%
