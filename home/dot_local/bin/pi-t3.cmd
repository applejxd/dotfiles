@echo off
rem see docs/spec/shell.md#t3-code-から起動する-pi-の入口-pi-t3
setlocal EnableExtensions DisableDelayedExpansion
if defined LOCALAPPDATA if exist "%LOCALAPPDATA%\Programs\pi\current\pi.exe" goto :run_standalone
if defined MISE_DATA_DIR (
  set "_PI_INSTALLS_DIR=%MISE_DATA_DIR%\installs\aqua-earendil-works-pi"
) else (
  if not defined LOCALAPPDATA goto :fallback_path
  set "_PI_INSTALLS_DIR=%LOCALAPPDATA%\mise\installs\aqua-earendil-works-pi"
)
if not exist "%_PI_INSTALLS_DIR%\" goto :fallback_path

for /f "delims=" %%D in ('call "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -Command "Get-ChildItem -LiteralPath $env:_PI_INSTALLS_DIR -Directory | Where-Object { [version]::TryParse($_.Name, [ref]$null) } | Sort-Object { [version]$_.Name } -Descending | Select-Object -ExpandProperty Name" 2^>nul ^<nul') do (
  if exist "%_PI_INSTALLS_DIR%\%%D\pi.exe" (
    set "_PI_EXE=%_PI_INSTALLS_DIR%\%%D\pi.exe"
    goto :run_exe
  )
  if exist "%_PI_INSTALLS_DIR%\%%D\pi.cmd" (
    set "_PI_CMD=%_PI_INSTALLS_DIR%\%%D\pi.cmd"
    goto :run_cmd
  )
)

:fallback_path
for /f "delims=" %%P in ('where pi.exe 2^>nul ^| findstr /i /v /l /c:\mise\shims\') do (
  set "_PI_EXE=%%P"
  goto :run_exe
)
echo pi-t3: pi.exe not found (run chezmoi apply) 1>&2
exit /b 127

:run_standalone
"%LOCALAPPDATA%\Programs\pi\current\pi.exe" %*
exit /b %errorlevel%

:run_exe
"%_PI_EXE%" %*
exit /b %errorlevel%

:run_cmd
call "%_PI_CMD%" %*
exit /b %errorlevel%
