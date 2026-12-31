<#
  .SYNOPSIS
    Create a private directory that holds only ssh / scp / sftp shims for Git for Windows OpenSSH
  .DESCRIPTION
    Reuses the shim executable that scoop ships, so no self-built binary is needed:
    copy it as <name>.exe and write <name>.shim with the target path.
    The PowerShell profile puts this directory in front of PATH (git-ssh-path.ps1)
    only while ssh.exe and ssh.shim both exist, so this script keeps one rule:
    <name>.exe appears only after <name>.shim (no executable without a target).
    ssh-add / ssh-keygen / ssh-agent stay on Windows OpenSSH.
#>

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Nothing here may stop `chezmoi apply`
try {
  $scoopRoot = if ($env:SCOOP) { $env:SCOOP } else { Join-Path $env:USERPROFILE 'scoop' }
  # Same default shim as scoop itself (kills the child with the parent, passes the exit code)
  $template = $scoopRoot
  foreach ($part in 'apps', 'scoop', 'current', 'supporting', 'shims', 'kiennq', 'shim.exe') {
    $template = Join-Path $template $part
  }
  $directory = Join-Path (Join-Path (Join-Path $env:USERPROFILE '.local') 'share') 'git-ssh-shim'

  # Git is installed machine-wide or per user (%LOCALAPPDATA%\Programs), or somewhere else on PATH
  $roots = @()
  if ($env:ProgramFiles) { $roots += Join-Path $env:ProgramFiles 'Git' }
  if ($env:LOCALAPPDATA) { $roots += Join-Path (Join-Path $env:LOCALAPPDATA 'Programs') 'Git' }
  # <root>\cmd\git.exe (anything else on PATH, e.g. a shim, does not tell where Git is)
  foreach ($git in @(Get-Command git.exe -CommandType Application -All -ErrorAction SilentlyContinue)) {
    $cmd = Split-Path $git.Source
    if ((Split-Path -Leaf $cmd) -ne 'cmd') { continue }
    $root = Split-Path $cmd
    if ($root) { $roots += $root }
  }
  $gitBin = $null
  foreach ($root in $roots) {
    $bin = Join-Path (Join-Path $root 'usr') 'bin'
    $ssh = Join-Path $bin 'ssh.exe'
    if (-not (Test-Path -LiteralPath $ssh)) { continue }
    try { $kex = & $ssh -Q kex } catch { continue }
    # Post-quantum key exchange is the only reason to switch
    if ($kex -match '^(mlkem768|sntrup761)x25519') {
      $gitBin = $bin
      break
    }
  }

  if (-not $gitBin -or -not (Test-Path -LiteralPath $template)) {
    # An existing shim is left as it is: running shells already have it on PATH.
    # Use DOTFILES_GIT_SSH=0 to turn the switch off.
    Write-Host 'git-ssh-shim: skipped (needs scoop and Git for Windows with post-quantum OpenSSH; try: winget upgrade Git.Git)'
    exit 0
  }
  $null = New-Item -ItemType Directory -Force -Path $directory

  # ssh goes last: the directory is enabled only after the others are in place
  foreach ($name in 'scp', 'sftp', 'ssh') {
    $target = Join-Path $gitBin "$name.exe"
    if (-not (Test-Path -LiteralPath $target)) { continue }
    $shim = Join-Path $directory "$name.exe"
    $config = Join-Path $directory "$name.shim"
    $line = "path = `"$target`""
    # .NET reads and writes UTF-8 without BOM, which is what the shim expects
    if (-not (Test-Path -LiteralPath $config) -or [System.IO.File]::ReadAllText($config).TrimEnd() -ne $line) {
      [System.IO.File]::WriteAllText("$config.new", "$line`r`n", [System.Text.UTF8Encoding]::new($false))
      Move-Item -LiteralPath "$config.new" -Destination $config -Force
      Write-Host "git-ssh-shim: $shim -> $target"
    }
    # Never rewrite an existing shim executable: it may be running
    if (-not (Test-Path -LiteralPath $shim)) {
      Copy-Item -LiteralPath $template -Destination "$shim.new" -Force
      Move-Item -LiteralPath "$shim.new" -Destination $shim -Force
    }
  }
} catch {
  Write-Warning "git-ssh-shim: not updated: $($_.Exception.Message)"
}
