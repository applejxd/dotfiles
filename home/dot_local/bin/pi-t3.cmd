@echo off
rem T3 Code on Windows launches pi via this wrapper without going through mise\shims.
rem stdout and stdin are reserved for pi RPC; emit nothing on stdout here.
rem see docs/spec/shell.md#t3-code-から起動する-pi-の入口-pi-t3
setlocal
if defined LOCALAPPDATA if exist "%LOCALAPPDATA%\Programs\pi\current\pi.exe" goto :run_standalone
if not defined LOCALAPPDATA goto :fallback_path
set "_PI_EXE="
set "_PI_CMD="
for /f "delims=" %%D in ('dir /b /ad /on "%LOCALAPPDATA%\mise\installs\aqua-earendil-works-pi" 2^>nul') do (
  if exist "%LOCALAPPDATA%\mise\installs\aqua-earendil-works-pi\%%D\pi.exe" (
    set "_PI_EXE=%LOCALAPPDATA%\mise\installs\aqua-earendil-works-pi\%%D\pi.exe"
    set "_PI_CMD="
  ) else if exist "%LOCALAPPDATA%\mise\installs\aqua-earendil-works-pi\%%D\pi.cmd" (
    set "_PI_EXE="
    set "_PI_CMD=%LOCALAPPDATA%\mise\installs\aqua-earendil-works-pi\%%D\pi.cmd"
  )
)
if defined _PI_EXE goto :run_exe
if defined _PI_CMD goto :run_cmd

:fallback_path
for /f "delims=" %%P in ('where pi.exe 2^>nul') do (
  echo %%P | findstr /i /c:"\mise\shims\" >nul
  if errorlevel 1 (
    set "_PI_EXE=%%P"
    goto :run_exe
  )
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
