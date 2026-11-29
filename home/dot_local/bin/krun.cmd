@echo off
rem krun Windows wrapper -> %USERPROFILE%\.local\bin\krun
setlocal
set "SCRIPT=%USERPROFILE%\.local\bin\krun"
if not exist "%SCRIPT%" goto :missing
set "PYTHONUTF8=1"
where py >nul 2>&1
if errorlevel 1 goto :use_python
py -3 "%SCRIPT%" %*
exit /b %errorlevel%

:use_python
python "%SCRIPT%" %*
exit /b %errorlevel%

:missing
echo krun: script not found: %SCRIPT% (run chezmoi apply) 1>&2
exit /b 1
