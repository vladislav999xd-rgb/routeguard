@echo off
setlocal
set "MM_LOCAL_COURSES=1"
set "AI_ENABLED=0"
set "PYTHON_DOTENV_DISABLED=1"
call "%~dp0START-LOCAL.cmd"
exit /b %errorlevel%
