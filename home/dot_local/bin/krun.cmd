@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "SCRIPT=%USERPROFILE%\.local\bin\krun"
if not exist "%SCRIPT%" goto :missing
set "PYTHONUTF8=1"
where py >nul 2>nul || goto :use_python
py -3 -c "" >nul 2>nul || goto :use_python
py -3 -X utf8 "%SCRIPT%" %*
exit /b %errorlevel%

:use_python
for /f "delims=" %%P in ('where python 2^>nul ^| findstr /i /v /l /c:\WindowsApps\') do if /i "%%~xP"==".exe" (
  set "PYTHON_EXE=%%P"
  goto :run_python
)
echo krun: Python 3 not found. Install Python 3 or add it to PATH. 1>&2
exit /b 1

:run_python
"%PYTHON_EXE%" -X utf8 "%SCRIPT%" %*
exit /b %errorlevel%

:missing
echo krun: script not found: "%SCRIPT%" ^(run chezmoi apply^) 1>&2
exit /b 1
