@echo off
rem tachy Windows wrapper -> %USERPROFILE%\.agents\skills\ai-pr-pipeline\scripts\ai_pr_cli.py
setlocal
set "SCRIPT=%USERPROFILE%\.agents\skills\ai-pr-pipeline\scripts\ai_pr_cli.py"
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
echo tachy: script not found: %SCRIPT% (run chezmoi apply) 1>&2
exit /b 1
