"""WSL 永続化設定 (.wslconfig) と Windows ログオン時自動起動タスクの試験。

- `home/dot_wslconfig.tmpl` が個人・非個人ユーザーどちらの Windows でも
  `[general] instanceIdleTimeout=-1`・`[wsl2] vmIdleTimeout=-1` を含み、
  ASCII のみ・INI 構文正当で、`memory=48GB` は引き続き `applejxd` 限定であることを確かめる。
- `home/.chezmoiscripts/300_windows/run_after_355_wsl_autostart.ps1` の UTF-8 BOM・
  静的仕様・PowerShell 5.1 / 7 両方での構文解析およびモック実行（初回登録・冪等スキップ・
  差異時更新・Disabled 時更新・WSL 未導入・ディストロ無し・WSL 失敗・例外時 exit 0）を確かめる。

see docs/spec/platform-wsl.md
"""

from __future__ import annotations

import configparser
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WSLCONFIG = ROOT / "home/dot_wslconfig.tmpl"
AUTOSTART = ROOT / "home/.chezmoiscripts/300_windows/run_after_355_wsl_autostart.ps1"
BACKSLASH = chr(92)


def _chezmoi() -> str:
    chezmoi = shutil.which("chezmoi")
    if chezmoi is None:
        pytest.skip("chezmoi is not installed")
    return chezmoi


def _powershells() -> list[str]:
    found = [shutil.which(name) for name in ("powershell", "pwsh")]
    return [path for path in found if path]


def _render_wslconfig(
    username: str,
    *,
    num_processors: str | None = None,
    override_processors: bool = False,
    work: bool | None = None,
) -> str:
    data: dict[str, object] = {"chezmoi": {"os": "windows", "username": username}}
    if work is not None:
        data["work"] = work
    if override_processors:
        # Windows 版 Go / chezmoi は CreateProcess 時に NUMBER_OF_PROCESSORS をカーネル論理 CPU 数で再設定しうるため、
        # 任意のコア数を検証するテストでは wsl_host_processors キーで注入する。
        data["wsl_host_processors"] = "" if num_processors is None else num_processors
    template = (
        "{{ with " + json.dumps(json.dumps(data)) + " | fromJson }}\n"
        + WSLCONFIG.read_text(encoding="utf-8")
        + "\n{{ end }}"
    )
    result = subprocess.run(
        [_chezmoi(), "--source", str(ROOT / "home"), "execute-template"],
        input=template,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


# ---- home/dot_wslconfig.tmpl ----


def test_wslconfig_source_is_ascii_only_and_has_no_inline_comments():
    raw = WSLCONFIG.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), ".wslconfig に BOM を付けない"
    text = raw.decode("ascii")  # 非 ASCII があれば UnicodeDecodeError
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "{{")):
            continue
        assert "#" not in line and ";" not in line, f"inline comment on line {lineno}: {line!r}"


@pytest.mark.parametrize(
    ("username", "has_memory_cap"),
    [
        ("applejxd", True),
        ("HOST" + BACKSLASH + "applejxd", True),
        ("HOST" + BACKSLASH + "APPLEJXD", True),
        ("other-user", False),
        ("CORP" + BACKSLASH + "workuser", False),
    ],
)
def test_wslconfig_rendered_for_all_windows_users(username, has_memory_cap):
    rendered = _render_wslconfig(username)
    # 描画後も ASCII のみ・インラインコメントなし
    rendered.encode("ascii")
    for line in rendered.splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            assert "#" not in line and ";" not in line, line

    parser = configparser.ConfigParser(inline_comment_prefixes=())
    parser.read_string(rendered)

    assert parser.get("general", "instanceIdleTimeout") == "-1"
    assert parser.get("wsl2", "vmIdleTimeout") == "-1"
    assert parser.get("wsl2", "networkingMode") == "mirrored"
    assert parser.get("experimental", "autoMemoryReclaim") == "gradual"

    if has_memory_cap:
        assert parser.get("wsl2", "memory") == "48GB"
    else:
        assert not parser.has_option("wsl2", "memory")


@pytest.mark.parametrize(
    ("username", "work_override", "raw_procs", "expected_procs"),
    [
        # 自宅 PC (applejxd, is-work == false): 従来の 25% 予約（最低 2）を上限キャップなしで維持
        ("applejxd", None, None, None),
        ("applejxd", None, "", None),
        ("applejxd", None, "invalid", None),
        ("applejxd", None, "2", None),
        ("applejxd", None, "3", None),
        ("applejxd", None, "4", "2"),
        ("applejxd", None, "8", "6"),
        ("applejxd", None, "12", "9"),
        ("applejxd", None, "16", "12"),
        ("applejxd", None, "20", "15"),
        ("applejxd", None, "22", "17"),
        ("applejxd", None, "24", "18"),
        ("applejxd", None, "32", "24"),
        ("applejxd", None, "64", "48"),
        # 会社 PC (is-work == true): min(16, 現行計算値) となり小 CPU 機を悪化させず 32 CPU 機は 16 になる
        ("worker", None, None, None),
        ("worker", None, "3", None),
        ("worker", None, "4", "2"),
        ("worker", None, "8", "6"),
        ("worker", None, "12", "9"),
        ("worker", None, "16", "12"),
        ("worker", None, "20", "15"),
        ("worker", None, "21", "16"),
        ("worker", None, "22", "16"),
        ("worker", None, "24", "16"),
        ("worker", None, "32", "16"),
        ("worker", None, "64", "16"),
        # chezmoi.toml [data] work = true / false による明示上書きにも追従する
        ("applejxd", True, "32", "16"),
        ("worker", False, "32", "24"),
    ],
)
def test_wslconfig_reserves_host_cpu_cores_dynamically(username, work_override, raw_procs, expected_procs):
    """自宅機は 25%（最低 2）予約を維持し、会社機は min(16, 現行計算値) に抑えてホスト応答性を確保する。"""
    rendered = _render_wslconfig(
        username,
        num_processors=raw_procs,
        override_processors=True,
        work=work_override,
    )
    rendered.encode("ascii")
    assert "wsl --shutdown" in rendered
    parser = configparser.ConfigParser(inline_comment_prefixes=())
    parser.read_string(rendered)
    if expected_procs is None:
        assert not parser.has_option("wsl2", "processors")
    else:
        assert "T3/Pi" in rendered and "endpoint" in rendered
        assert parser.get("wsl2", "processors") == expected_procs


# ---- run_after_355_wsl_autostart.ps1 (static) ----


def test_autostart_script_is_utf8_bom_and_for_all_windows_machines():
    raw = AUTOSTART.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM が必要"
    text = raw.decode("utf-8-sig")
    # 全 Windows 機対象（テンプレート分岐なし）
    assert "{{" not in text
    assert "is-work" not in text
    assert "applejxd" not in text.lower()
    # 管理者昇格は行わない
    assert "RunAs" not in text
    # タスク名・コマンド・バッテリー設定
    assert "DotfilesWslAutostart" in text
    assert "conhost.exe" in text
    assert "--headless wsl.exe -- true" in text
    assert "-AllowStartIfOnBatteries" in text
    assert "-DontStopIfGoingOnBatteries" in text
    assert "-LogonType Interactive" in text
    assert "-RunLevel Limited" in text
    assert "DOTFILES_WSL_EXE" in text


# ---- run_after_355_wsl_autostart.ps1 (Windows PowerShell 5.1 & pwsh 7) ----

# 偽の wsl.exe。FAKE_WSL_MODE で挙動を変える（実機の WSL・タスクスケジューラには触れない）
FAKE_WSL = r"""
using System;
using System.Text;

public static class FakeWsl {
  public static int Main(string[] args) {
    string mode = Environment.GetEnvironmentVariable("FAKE_WSL_MODE") ?? "ubuntu";
    string call = string.Join(" ", args);
    if (call == "-l -q") {
      switch (mode) {
        case "ubuntu":
          Console.Out.Write("Ubuntu\r\n");
          return 0;
        case "utf16":
          byte[] data = Encoding.Unicode.GetBytes("Ubuntu\r\n");
          Console.OpenStandardOutput().Write(data, 0, data.Length);
          return 0;
        case "empty":
          Console.Out.Write("\r\n");
          return 0;
        case "fail":
          Console.Error.Write("WSL failed");
          return 1;
        default:
          return 2;
      }
    }
    return 0;
  }
}
"""


@pytest.fixture(scope="module")
def fake_wsl(tmp_path_factory) -> Path:
    if os.name != "nt" or not shutil.which("powershell"):
        pytest.skip("偽の wsl.exe は Windows PowerShell (Add-Type) で作る")
    work = tmp_path_factory.mktemp("fake-wsl")
    source = work / "fake_wsl.cs"
    source.write_text(FAKE_WSL, encoding="utf-8")
    exe = work / "wsl.exe"
    build = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            f"Add-Type -TypeDefinition (Get-Content -Raw -Encoding UTF8 '{source}') "
            f"-OutputAssembly '{exe}' -OutputType ConsoleApplication",
        ],
        capture_output=True,
        check=False,
    )
    assert exe.exists(), build.stderr.decode("utf-8", errors="replace")
    return exe


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell 専用試験")
@pytest.mark.parametrize("shell", _powershells() or ["powershell"])
def test_autostart_script_parses_cleanly_in_powershell(shell):
    if not shutil.which(shell):
        pytest.skip(f"{shell} is not available on this platform")
    harness = (
        "$errors = $null; "
        f"[System.Management.Automation.Language.Parser]::ParseFile('{AUTOSTART}', [ref]$null, [ref]$errors) | Out-Null; "
        "if ($errors.Count -gt 0) { $errors | ForEach-Object { Write-Error $_.Message }; exit 1 }"
    )
    result = subprocess.run(
        [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", harness],
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, (result.stdout + result.stderr).decode("utf-8", errors="replace")


# タスクスケジューラ関連コマンドレットをローカル関数で差し替え、実機タスクを一切変更せずに動作検証する
MOCK_HARNESS = r"""
$ErrorActionPreference = 'Stop'
. $env:AUTOSTART_SCRIPT

$script:RegisteredCalls = New-Object System.Collections.Generic.List[object]
$script:MockExistingTask = $null
$script:MockRegisterThrows = ($env:MOCK_REGISTER_THROWS -eq '1')

$expectedUser = Get-WslAutostartCurrentUser
$expectedShortUser = if ($expectedUser -match '\\([^\\]+)$') { $Matches[1] } else { $expectedUser }

function New-MockTask {
  param(
    [string]$Execute = 'conhost.exe',
    [string]$Arguments = '--headless wsl.exe -- true',
    [string]$TriggerType = 'MSFT_TaskLogonTrigger',
    [bool]$TriggerEnabled = $true,
    [string]$TriggerUser = $expectedUser,
    [string]$Delay = 'PT15S',
    [string]$PrincipalUser = $expectedShortUser,
    [string]$LogonType = 'Interactive',
    [string]$RunLevel = 'Limited',
    [bool]$DisallowBattery = $false,
    [bool]$StopBattery = $false,
    [string]$MultipleInstances = 'IgnoreNew',
    [string]$TimeLimit = 'PT5M',
    [bool]$StartWhenAvailable = $true,
    [string]$State = 'Ready',
    [string]$TaskPath = '\'
  )
  return [pscustomobject]@{
    TaskName  = 'DotfilesWslAutostart'
    TaskPath  = $TaskPath
    State     = $State
    Actions   = @([pscustomobject]@{ Execute = $Execute; Arguments = $Arguments })
    Triggers  = @([pscustomobject]@{
      CimClass = [pscustomobject]@{ CimClassName = $TriggerType }
      Enabled  = $TriggerEnabled
      UserId   = $TriggerUser
      Delay    = $Delay
    })
    Principal = [pscustomobject]@{ UserId = $PrincipalUser; LogonType = $LogonType; RunLevel = $RunLevel }
    Settings  = [pscustomobject]@{
      DisallowStartIfOnBatteries = $DisallowBattery
      StopIfGoingOnBatteries     = $StopBattery
      MultipleInstances          = $MultipleInstances
      ExecutionTimeLimit         = $TimeLimit
      StartWhenAvailable         = $StartWhenAvailable
    }
  }
}

switch ($env:MOCK_EXISTING) {
  'none'      { $script:MockExistingTask = $null }
  'same'      { $script:MockExistingTask = New-MockTask }
  'diff-arg'  { $script:MockExistingTask = New-MockTask -Arguments '--headless wsl.exe -- sleep 1' }
  'diff-delay'{ $script:MockExistingTask = New-MockTask -Delay '' }
  'diff-bat'  { $script:MockExistingTask = New-MockTask -DisallowBattery $true }
  'disabled'  { $script:MockExistingTask = New-MockTask -State 'Disabled' }
  'diff-user' { $script:MockExistingTask = New-MockTask -TriggerUser 'OTHER\someone' }
}

$mockGetTask = {
  param($Name)
  if ($script:MockExistingTask -and $Name -eq $script:MockExistingTask.TaskName) {
    return $script:MockExistingTask
  }
  return $null
}

$mockSaveTask = {
  param($Name, $Action, $Trigger, $Principal, $Settings, $Description)
  if ($script:MockRegisterThrows) {
    throw 'Simulated Access Denied'
  }
  $script:RegisteredCalls.Add([pscustomobject]@{
    TaskName                   = $Name
    Execute                    = $Action.Execute
    Arguments                  = $Action.Arguments
    TriggerDelay               = $Trigger.Delay
    TriggerUser                = $Trigger.UserId
    PrincipalUser              = $Principal.UserId
    LogonType                  = [string]$Principal.LogonType
    RunLevel                   = [string]$Principal.RunLevel
    DisallowStartIfOnBatteries = [bool]$Settings.DisallowStartIfOnBatteries
    StopIfGoingOnBatteries     = [bool]$Settings.StopIfGoingOnBatteries
    MultipleInstances          = [string]$Settings.MultipleInstances
    ExecutionTimeLimit         = [string]$Settings.ExecutionTimeLimit
    StartWhenAvailable         = [bool]$Settings.StartWhenAvailable
    Description                = $Description
  }) | Out-Null
}

$outcome = Register-WslAutostartTask -User $expectedUser -GetTask $mockGetTask -SaveTask $mockSaveTask
$payload = [pscustomobject]@{
  ExpectedUser    = $expectedUser
  Outcome         = $outcome
  RegisteredCount = $script:RegisteredCalls.Count
  Registered      = $script:RegisteredCalls.ToArray()
}
$payload | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $env:RESULT_JSON -Encoding UTF8
"""

MOCK_SCHEDULER_CASES = [
    ("missing", "none", False, "skipped-no-wsl", 0),
    ("empty", "none", False, "skipped-no-distro", 0),
    ("fail", "none", False, "skipped-wsl-error", 0),
    ("ubuntu", "none", False, "created", 1),
    ("utf16", "none", False, "created", 1),
    ("ubuntu", "same", False, "unchanged", 0),
    ("ubuntu", "diff-arg", False, "updated", 1),
    ("ubuntu", "diff-delay", False, "updated", 1),
    ("ubuntu", "diff-bat", False, "updated", 1),
    ("ubuntu", "disabled", False, "updated", 1),
    ("ubuntu", "diff-user", False, "updated", 1),
    ("ubuntu", "none", True, "error", 0),
]


# Linux CI の max-skipped 予算 (120) を膨らませないよう、12 ケースをテスト内で反復する
@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell 専用試験")
@pytest.mark.parametrize("shell", _powershells() or ["powershell"])
def test_autostart_script_behaviors_with_mocked_scheduler(tmp_path, fake_wsl, shell):
    if not shutil.which(shell):
        pytest.skip(f"{shell} is not available on this platform")

    harness_path = tmp_path / "harness.ps1"
    harness_path.write_bytes(b"\xef\xbb\xbf" + MOCK_HARNESS.encode("utf-8"))

    for idx, (wsl_mode, existing, throws, expected_outcome, expected_count) in enumerate(
        MOCK_SCHEDULER_CASES
    ):
        case_label = f"{wsl_mode}/{existing}/throws={throws}"
        result_json = tmp_path / f"result-{idx}.json"

        env = dict(os.environ)
        env["AUTOSTART_SCRIPT"] = str(AUTOSTART)
        env["RESULT_JSON"] = str(result_json)
        env["MOCK_EXISTING"] = existing
        env["MOCK_REGISTER_THROWS"] = "1" if throws else "0"
        if wsl_mode == "missing":
            env["DOTFILES_WSL_EXE"] = str(tmp_path / "nonexistent-wsl.exe")
        else:
            env["DOTFILES_WSL_EXE"] = str(fake_wsl)
            env["FAKE_WSL_MODE"] = wsl_mode

        proc = subprocess.run(
            [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(harness_path)],
            capture_output=True,
            env=env,
            check=False,
            timeout=120,
        )
        assert proc.returncode == 0, (
            f"[{case_label}] " + (proc.stdout + proc.stderr).decode("utf-8", errors="replace")
        )
        assert result_json.exists(), case_label
        data = json.loads(result_json.read_text(encoding="utf-8-sig"))
        assert data["Outcome"] == expected_outcome, case_label
        assert data["RegisteredCount"] == expected_count, case_label

        if expected_count == 1:
            reg = (
                data["Registered"][0]
                if isinstance(data["Registered"], list)
                else data["Registered"]
            )
            assert reg["TaskName"] == "DotfilesWslAutostart", case_label
            assert reg["Execute"] == "conhost.exe", case_label
            assert reg["Arguments"] == "--headless wsl.exe -- true", case_label
            assert reg["TriggerDelay"] == "PT15S", case_label
            assert reg["TriggerUser"] == data["ExpectedUser"], case_label
            assert reg["PrincipalUser"] == data["ExpectedUser"], case_label
            assert reg["LogonType"] == "Interactive", case_label
            assert reg["RunLevel"] == "Limited", case_label
            assert reg["DisallowStartIfOnBatteries"] is False, case_label
            assert reg["StopIfGoingOnBatteries"] is False, case_label
            assert reg["MultipleInstances"] == "IgnoreNew", case_label
            assert reg["ExecutionTimeLimit"] == "PT5M", case_label
            assert reg["StartWhenAvailable"] is True, case_label
            assert "chezmoi" in reg["Description"], case_label


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell 専用試験")
@pytest.mark.parametrize("shell", _powershells() or ["powershell"])
def test_autostart_script_direct_invocation_exits_0_when_wsl_missing(tmp_path, shell):
    if not shutil.which(shell):
        pytest.skip(f"{shell} is not available on this platform")
    env = dict(os.environ)
    env["DOTFILES_WSL_EXE"] = str(tmp_path / "no-such-wsl.exe")
    proc = subprocess.run(
        [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(AUTOSTART)],
        capture_output=True,
        env=env,
        check=False,
        timeout=60,
    )
    assert proc.returncode == 0, (proc.stdout + proc.stderr).decode("utf-8", errors="replace")
    output = (proc.stdout + proc.stderr).decode("utf-8", errors="replace")
    assert "WSL autostart:" in output
