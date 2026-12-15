<#
  .SYNOPSIS
    Disable the Alt+Shift input-language switch hotkey (HKCU, every apply)
  .DESCRIPTION
    Sets Hotkey and Language Hotkey to '3' (not assigned) so Alt+Shift combinations
    do not accidentally switch to an injected US layout. Only writes when values differ.
    see docs/spec/windows-settings.md#入力言語の切替ホットキー
#>

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$toggleKey = 'HKCU:\Keyboard Layout\Toggle'
$item = Get-Item -LiteralPath $toggleKey -ErrorAction Ignore

foreach ($name in 'Hotkey', 'Language Hotkey') {
  $current = if ($null -eq $item) { $null } else { $item.GetValue($name, $null) }
  if ("$current" -eq '3') { continue }
  if ($null -eq $item) {
    New-Item -Path $toggleKey -Force | Out-Null
    $item = Get-Item -LiteralPath $toggleKey -ErrorAction Ignore
  }
  New-ItemProperty -LiteralPath $toggleKey -Name $name -PropertyType String -Value '3' -Force | Out-Null
}
