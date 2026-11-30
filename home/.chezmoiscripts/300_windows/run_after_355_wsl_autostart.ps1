Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Windows ログオン時に既定の WSL ディストロを 1 回だけヘッドレス起動するスケジュールタスクを登録する。
# `.wslconfig` の `instanceIdleTimeout=-1` / `vmIdleTimeout=-1` と組にして、再起動・ログオン後も
# systemd サービス (sshd・t3code.service 等) を常駐させる。管理者権限不要、全 Windows 機対象。
# 状態が確認できない・WSL やディストロが無いときは警告または案内して 0 で終える (apply を止めない)。
# see docs/spec/platform-wsl.md

$script:WslAutostartTaskName = 'DotfilesWslAutostart'
$script:WslAutostartExecute = 'conhost.exe'
$script:WslAutostartArguments = '--headless wsl.exe -- true'
$script:WslAutostartDelay = 'PT15S'
$script:WslAutostartExecutionTimeLimitMinutes = 5
$script:WslAutostartExecutionTimeLimitIso = 'PT5M'

function Resolve-WslAutostartExe {
  if ($env:DOTFILES_WSL_EXE) {
    if (Test-Path -LiteralPath $env:DOTFILES_WSL_EXE -PathType Leaf) {
      return $env:DOTFILES_WSL_EXE
    }
    return $null
  }
  $systemWsl = Join-Path ([Environment]::GetFolderPath('System')) 'wsl.exe'
  if (Test-Path -LiteralPath $systemWsl -PathType Leaf) {
    return $systemWsl
  }
  $cmd = Get-Command wsl.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($cmd) { return $cmd.Source }
  return $null
}

# wsl.exe を時間を区切って実行する。WSL_UTF8=1 を付け、NUL 文字も除いて安全に読む。
function Invoke-WslAutostartCommand {
  param(
    [Parameter(Mandatory)][string]$Executable,
    [Parameter(Mandatory)][string[]]$Arguments,
    [int]$TimeoutSeconds = 15
  )
  $info = New-Object System.Diagnostics.ProcessStartInfo
  $info.FileName = $Executable
  $info.Arguments = $Arguments -join ' '
  $info.UseShellExecute = $false
  $info.CreateNoWindow = $true
  $info.RedirectStandardOutput = $true
  $info.RedirectStandardError = $true
  $info.StandardOutputEncoding = [System.Text.Encoding]::UTF8
  $info.StandardErrorEncoding = [System.Text.Encoding]::UTF8
  $info.EnvironmentVariables['WSL_UTF8'] = '1'
  $process = [System.Diagnostics.Process]::Start($info)
  $stdout = $process.StandardOutput.ReadToEndAsync()
  $stderr = $process.StandardError.ReadToEndAsync()
  if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
    try { $process.Kill() } catch { Write-Verbose "kill failed: $($_.Exception.Message)" }
    return $null
  }
  $process.WaitForExit()
  return [pscustomobject]@{
    ExitCode = $process.ExitCode
    Output   = ($stdout.Result -replace "`0", '')
    Error    = ($stderr.Result -replace "`0", '')
  }
}

# 導入済みの WSL ディストロ一覧を返す。確認に失敗したときは $null (0 件の空配列とは区別する)。
function Get-WslAutostartDistros {
  param([Parameter(Mandatory)][string]$Executable)
  $result = Invoke-WslAutostartCommand -Executable $Executable -Arguments @('-l', '-q')
  if ($null -eq $result -or $result.ExitCode -ne 0) {
    return $null
  }
  $list = @()
  foreach ($line in ($result.Output -split "`r?`n")) {
    $name = $line.Trim()
    if ($name) { $list += $name }
  }
  return ,$list
}

function Get-WslAutostartCurrentUser {
  if ($env:USERDOMAIN -and $env:USERNAME) {
    return "$env:USERDOMAIN\$env:USERNAME"
  }
  return [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
}

function Get-WslAutostartProp {
  param($Object, [string]$Name)
  if ($null -eq $Object) { return $null }
  $prop = $Object.PSObject.Properties[$Name]
  if ($prop) { return $prop.Value }
  return $null
}

# 既存タスクが望む定義と一致しているか判定する。
function Test-WslAutostartTaskMatches {
  param(
    [Parameter(Mandatory)]$Task,
    [Parameter(Mandatory)][string]$ExpectedUser,
    [string]$ExpectedExecute = $script:WslAutostartExecute,
    [string]$ExpectedArguments = $script:WslAutostartArguments,
    [string]$ExpectedDelay = $script:WslAutostartDelay,
    [string]$ExpectedExecutionTimeLimit = $script:WslAutostartExecutionTimeLimitIso
  )
  $actions = @($Task.Actions)
  if ($actions.Count -ne 1) { return $false }
  $act = $actions[0]
  if ([string](Get-WslAutostartProp $act 'Execute') -ne $ExpectedExecute) { return $false }
  if ([string](Get-WslAutostartProp $act 'Arguments') -ne $ExpectedArguments) { return $false }

  $triggers = @($Task.Triggers)
  if ($triggers.Count -ne 1) { return $false }
  $trig = $triggers[0]
  $cimClass = Get-WslAutostartProp $trig 'CimClass'
  $trigType = if ($cimClass) { [string](Get-WslAutostartProp $cimClass 'CimClassName') } else { [string](Get-WslAutostartProp $trig 'TriggerType') }
  if ($trigType -ne 'MSFT_TaskLogonTrigger') { return $false }
  $trigEnabled = Get-WslAutostartProp $trig 'Enabled'
  if (-not [bool]$trigEnabled) { return $false }
  $trigUser = [string](Get-WslAutostartProp $trig 'UserId')
  if ($trigUser.ToLowerInvariant() -ne $ExpectedUser.ToLowerInvariant()) { return $false }
  if ([string](Get-WslAutostartProp $trig 'Delay') -ne $ExpectedDelay) { return $false }

  $principal = Get-WslAutostartProp $Task 'Principal'
  if ($null -eq $principal) { return $false }
  $principalUser = [string](Get-WslAutostartProp $principal 'UserId')
  if (-not $principalUser) { return $false }
  $expectedShort = if ($ExpectedUser -match '\\([^\\]+)$') { $Matches[1] } else { $ExpectedUser }
  if ($principalUser.ToLowerInvariant() -notin @($ExpectedUser.ToLowerInvariant(), $expectedShort.ToLowerInvariant())) { return $false }
  if ([string](Get-WslAutostartProp $principal 'LogonType') -ne 'Interactive') { return $false }
  if ([string](Get-WslAutostartProp $principal 'RunLevel') -ne 'Limited') { return $false }

  $settings = Get-WslAutostartProp $Task 'Settings'
  if ($null -eq $settings) { return $false }
  if ([bool](Get-WslAutostartProp $settings 'DisallowStartIfOnBatteries')) { return $false }
  if ([bool](Get-WslAutostartProp $settings 'StopIfGoingOnBatteries')) { return $false }
  if ([string](Get-WslAutostartProp $settings 'MultipleInstances') -ne 'IgnoreNew') { return $false }
  if ([string](Get-WslAutostartProp $settings 'ExecutionTimeLimit') -ne $ExpectedExecutionTimeLimit) { return $false }
  if (-not [bool](Get-WslAutostartProp $settings 'StartWhenAvailable')) { return $false }

  return $true
}

function New-WslAutostartTaskDefinition {
  param([Parameter(Mandatory)][string]$User)
  $action = New-ScheduledTaskAction -Execute $script:WslAutostartExecute -Argument $script:WslAutostartArguments
  $trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
  $trigger.Delay = $script:WslAutostartDelay
  $principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited
  $settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes $script:WslAutostartExecutionTimeLimitMinutes) `
    -StartWhenAvailable
  return [pscustomobject]@{
    TaskName  = $script:WslAutostartTaskName
    Action    = $action
    Trigger   = $trigger
    Principal = $principal
    Settings  = $settings
  }
}

function Register-WslAutostartTask {
  param(
    [string]$TaskName = $script:WslAutostartTaskName,
    [string]$User = (Get-WslAutostartCurrentUser),
    [scriptblock]$GetTask = { param($Name) Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue },
    [scriptblock]$SaveTask = {
      param($Name, $Action, $Trigger, $Principal, $Settings, $Description)
      Register-ScheduledTask `
        -TaskName $Name `
        -Action $Action `
        -Trigger $Trigger `
        -Principal $Principal `
        -Settings $Settings `
        -Description $Description `
        -Force | Out-Null
    },
    [switch]$DryRun
  )
  try {
    $wslExe = Resolve-WslAutostartExe
    if (-not $wslExe) {
      Write-Warning 'WSL autostart: wsl.exe が見つからないため、スケジュールタスクを登録しません'
      return 'skipped-no-wsl'
    }

    $distros = Get-WslAutostartDistros -Executable $wslExe
    if ($null -eq $distros) {
      Write-Warning 'WSL autostart: WSL の状態を確認できなかったため、スケジュールタスクを変更しません'
      return 'skipped-wsl-error'
    }
    if ($distros.Count -eq 0) {
      Write-Warning 'WSL autostart: 導入済みの WSL ディストロが無いため、スケジュールタスクを登録しません'
      return 'skipped-no-distro'
    }

    $existing = & $GetTask $TaskName |
      Where-Object { [string](Get-WslAutostartProp $_ 'TaskPath') -in @('', '\') } |
      Select-Object -First 1
    if ($existing) {
      $existingState = [string](Get-WslAutostartProp $existing 'State')
      if ($existingState -ne 'Disabled' -and (Test-WslAutostartTaskMatches -Task $existing -ExpectedUser $User)) {
        Write-Host "WSL autostart: タスク $TaskName は設定済みです"
        return 'unchanged'
      }
    }

    $def = New-WslAutostartTaskDefinition -User $User
    if ($DryRun) {
      $verb = if ($existing) { 'update' } else { 'create' }
      Write-Host "WSL autostart (dry-run): タスク $TaskName を $verb します ($($def.Action.Execute) $($def.Action.Arguments), Delay=$($def.Trigger.Delay))"
      return "dry-run-$verb"
    }

    $description = 'Start the default WSL distro headlessly at user logon (managed by chezmoi).'
    & $SaveTask $TaskName $def.Action $def.Trigger $def.Principal $def.Settings $description

    if ($existing) {
      Write-Host "WSL autostart: タスク $TaskName を更新しました"
      return 'updated'
    }
    Write-Host "WSL autostart: タスク $TaskName を登録しました"
    return 'created'
  } catch {
    Write-Warning "WSL autostart: スケジュールタスクの登録に失敗しました。何も変えずに終わります: $($_.Exception.Message)"
    return 'error'
  }
}

if ($MyInvocation.InvocationName -ne '.') {
  Register-WslAutostartTask | Out-Null
  exit 0
}
