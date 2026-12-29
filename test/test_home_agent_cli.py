"""家の機だけに AI CLI (agy・codex・copilot) を導入する chezmoi スクリプトの試験。

Linux (Ubuntu / WSL) 側は描画して実際に bash で動かす (curl は偽物)。
Windows 側の PowerShell は動かせないので静的に見る (実機の実行結果は docs に記録)。

see docs/spec/cli-management.md#家の機だけの-ai-cli
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LINUX = ROOT / "home/.chezmoiscripts/100_linux/run_after_128_home_agent_cli.sh.tmpl"
WINDOWS = ROOT / "home/.chezmoiscripts/300_windows/310_packages/run_after_316_home_agent_cli.ps1.tmpl"
CLIS = ("agy", "codex", "copilot")
SH_URLS = {
    "agy": "https://antigravity.google/cli/install.sh",
    "codex": "https://chatgpt.com/codex/install.sh",
    "copilot": "https://gh.io/copilot-install",
}
PS1_URLS = {
    "agy": "https://antigravity.google/cli/install.ps1",
    "codex": "https://chatgpt.com/codex/install.ps1",
}

# 家の機かどうかは is-work (会社 PC の判定の単一ソース) が決める
HOME_OR_WORK = [
    ({"chezmoi": {"username": "applejxd"}}, True),  # 家の機 (個人のユーザー名)
    ({"chezmoi": {"username": "applejxd"}, "work": True}, False),  # 個人のユーザー名でも、会社 PC と明示した機
    ({"chezmoi": {"username": "other-user"}}, False),  # 会社 PC とみなす
    ({"chezmoi": {"username": "other-user"}, "work": False}, True),  # 家の機と明示した機
]


def _chezmoi() -> str:
    chezmoi = shutil.which("chezmoi")
    if chezmoi is None:
        pytest.skip("chezmoi is not installed")
    return chezmoi


def _render(path: Path, data: dict) -> str:
    """`.` を指定のデータに差し替えて描画する (`is-work` も同じ `.` を見る)。"""
    template = (
        "{{ with "
        + json.dumps(json.dumps(data))
        + " | fromJson }}\n"
        + path.read_text(encoding="utf-8-sig")
        + "\n{{ end }}"
    )
    result = subprocess.run(
        [_chezmoi(), "--source", str(ROOT), "execute-template"],
        input=template,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.replace("\ufeff", "").strip()


@pytest.mark.parametrize(("data", "deployed"), HOME_OR_WORK)
def test_linux_script_is_only_for_home_machines(data, deployed):
    rendered = _render(LINUX, data)
    assert bool(rendered) is deployed
    if deployed:
        assert rendered.startswith("#!/usr/bin/env bash")
        for url in SH_URLS.values():
            assert url in rendered


@pytest.mark.parametrize(("data", "deployed"), HOME_OR_WORK)
def test_windows_script_is_only_for_home_machines(data, deployed):
    rendered = _render(WINDOWS, data)
    assert bool(rendered) is deployed
    if deployed:
        for url in PS1_URLS.values():
            assert url in rendered
        assert "{{" not in rendered, "env-path.ps1 の取り込みが描画されていない"


# 偽の curl: `-o <出力先> <URL>` を受け、URL に応じた偽のインストーラーを出力先へ複写する
CURL_STUB = r"""
echo "$*" >> "$CURL_LOG"
out=""; url=""
while [ $# -gt 0 ]; do
  case "$1" in -o) out="$2"; shift ;; http*) url="$1" ;; esac
  shift
done
case "$url" in
  *antigravity*) cli=agy ;;
  *chatgpt*) cli=codex ;;
  https://gh.io/copilot-install) cli=copilot ;;
  *) exit 22 ;;
esac
case " $FAIL_CLIS " in *" $cli "*) exit 22 ;; esac
cp "$INSTALLERS/$cli.sh" "$out"
"""

# 偽のインストーラー。実物と同じく ~/.local/bin (agy は -d の指定先) へ本体を置き、受け取った環境を REC_DIR へ記録する。
# agy の実物は、PATH に関わらず既存の rc ファイルへ追記する (2026-12-19 実測) ので、それも真似る。
FAKE_INSTALLER = r"""#!/bin/sh
dir="$HOME/.local/bin"
if [ "__CLI__" = copilot ]; then dir="${PREFIX:?PREFIX が必要}/bin"; fi
while [ $# -gt 0 ]; do
  case "$1" in -d) dir="$2"; shift ;; esac
  shift
done
case " $NO_PLACE_CLIS " in *" __CLI__ "*) ;; *)
  mkdir -p "$dir"; printf '#!/bin/sh\n' > "$dir/__CLI__"; chmod +x "$dir/__CLI__" ;;
esac
printf '%s' "${CODEX_NON_INTERACTIVE:-}" > "$REC_DIR/env-__CLI__"
printf '%s' "$PATH" > "$REC_DIR/path-__CLI__"
printf '%s' "$HOME" > "$REC_DIR/home-__CLI__"
IFS= read -r line || true
printf '%s' "$line" > "$REC_DIR/stdin-__CLI__"
__RC_APPEND__
exit 0
"""
RC_APPEND = {
    "agy": 'for f in .bashrc .zshrc .profile; do [ -f "$HOME/$f" ] && echo "# Added by installer" >> "$HOME/$f"; done',
    "codex": "true",
    "copilot": 'command -v copilot >/dev/null || echo "# Added by installer" >> "$HOME/.profile"',
}
SEED_RC = {".bashrc": "# seed bashrc\n", ".zshrc": "# seed zshrc\n", ".profile": "# seed profile\n"}


class Host:
    """偽の HOME と、呼ばれた引数を記録する偽の `curl`。3 つの CLI は最初は PATH に無い。"""

    def __init__(self, tmp_path: Path):
        self.home = tmp_path / "home"
        self.home.mkdir()
        for name, text in SEED_RC.items():
            (self.home / name).write_text(text, encoding="utf-8")
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.rec = tmp_path / "rec"
        self.rec.mkdir()
        self.installers = tmp_path / "installers"
        self.installers.mkdir()
        for cli in CLIS:
            (self.installers / f"{cli}.sh").write_text(
                FAKE_INSTALLER.replace("__CLI__", cli).replace("__RC_APPEND__", RC_APPEND[cli]),
                encoding="utf-8",
            )
        self.log = tmp_path / "curl.log"
        # PATH は bin だけにして、実物の curl や CLI に届かないようにする。スクリプトが使う道具だけを写す
        for tool in ("bash", "sh", "mktemp", "rm", "mkdir", "chmod", "cat", "cp", "mv", "tail", "timeout"):
            found = shutil.which(tool)
            if found is not None and os.name != "nt":
                (self.bin / tool).symlink_to(found)
        self.script = tmp_path / "128.sh"
        self.script.write_text(
            _render(LINUX, {"chezmoi": {"username": "applejxd"}}) + "\n",
            encoding="utf-8",
            newline="\n",
        )

    def stub(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text(f"#!/bin/bash\n{body}\n", encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def curl(self) -> None:
        self.stub("curl", CURL_STUB)

    def run(
        self, *, fail: tuple[str, ...] = (), no_place: tuple[str, ...] = ()
    ) -> subprocess.CompletedProcess[str]:
        if os.name == "nt":
            pytest.skip("Unix のスクリプト")
        bash = shutil.which("bash")
        if bash is None:
            pytest.skip("bash is not installed")
        env = {
            "HOME": str(self.home),
            "PATH": str(self.bin),
            "CURL_LOG": str(self.log),
            "REC_DIR": str(self.rec),
            "INSTALLERS": str(self.installers),
            "FAIL_CLIS": " ".join(fail),
            "NO_PLACE_CLIS": " ".join(no_place),
        }
        return subprocess.run(
            [bash, str(self.script)],
            # 端末から切り離されていなければ、インストーラーが読んでしまう入力
            input="y\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
            timeout=30,
        )

    def curl_calls(self) -> str:
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""

    def recorded(self, kind: str, name: str) -> str:
        return (self.rec / f"{kind}-{name}").read_text(encoding="utf-8")

    def cli(self, name: str) -> Path:
        return self.home / ".local" / "bin" / name

    def rc_files(self) -> dict[str, str]:
        return {n: (self.home / n).read_text(encoding="utf-8") for n in SEED_RC}


@pytest.fixture
def host(tmp_path) -> Host:
    h = Host(tmp_path)
    h.curl()
    return h


def test_linux_installs_all_with_the_official_installers(host):
    result = host.run()
    assert result.returncode == 0, result.stderr
    for name in CLIS:
        assert host.cli(name).exists(), name
        assert f"{name} を導入しました" in result.stdout
        # 取得先は公式のインストーラー
        assert SH_URLS[name] in host.curl_calls()
    # 本体を pipe で流さず、-o でファイルへ取る
    assert host.curl_calls().count(" -o ") == len(CLIS)


@pytest.mark.parametrize("present", CLIS)
def test_linux_skips_a_cli_that_is_already_on_path(host, present):
    host.stub(present, "true")
    result = host.run()
    assert result.returncode == 0, result.stderr
    assert f"{present} は導入済みです" in result.stdout
    assert SH_URLS[present] not in host.curl_calls(), "導入済みなら取得しない"
    assert not host.cli(present).exists()
    assert all(host.cli(n).exists() for n in CLIS if n != present), "他の CLI は導入する"


@pytest.mark.parametrize("present", CLIS)
def test_linux_skips_a_cli_that_is_already_in_local_bin(host, present):
    # PATH に ~/.local/bin が無い apply でも、既に導入済みのものを入れ直さない
    host.cli(present).parent.mkdir(parents=True)
    host.cli(present).write_text("#!/bin/sh\n", encoding="utf-8")
    host.cli(present).chmod(0o755)
    result = host.run()
    assert result.returncode == 0, result.stderr
    assert SH_URLS[present] not in host.curl_calls()


@pytest.mark.parametrize("broken", CLIS)
@pytest.mark.parametrize("mode", ["fail", "no_place"], ids=["取得失敗", "コマンドが入らない"])
def test_linux_failure_warns_but_does_not_stop_the_others(host, broken, mode):
    # 外部インストーラーの一時的な不調で apply 全体を止めない。run_after_ なので次の apply で走り直す
    result = host.run(**{mode: (broken,)})
    assert result.returncode == 0, result.stderr
    assert not host.cli(broken).exists()
    assert f"{broken} の導入に失敗しました" in result.stderr
    assert f"{broken} を導入しました" not in result.stdout
    assert all(host.cli(n).exists() for n in CLIS if n != broken), "他の CLI は導入する"


def test_linux_without_curl_is_skipped_quietly(host):
    # curl が無い機でも apply を止めない (PATH は偽物のディレクトリだけで、curl を置かなければ届かない)
    (host.bin / "curl").unlink()
    result = host.run()
    assert result.returncode == 0, result.stderr
    assert "curl が無い" in result.stderr
    assert not any(host.cli(n).exists() for n in CLIS)


def test_linux_installers_run_non_interactively_and_detached_from_stdin(host):
    # codex のインストーラーは、既定だと端末へ「Start Codex now?」と尋ねる。尋ねさせず、入力も渡さない
    result = host.run()
    assert result.returncode == 0, result.stderr
    for name in CLIS:
        assert host.recorded("env", name) == "1"
        assert host.recorded("stdin", name) == ""


def test_linux_installers_see_local_bin_first_on_path(host):
    # codex のインストーラーは、~/.local/bin が PATH に無いと rc ファイルへ追記する。先頭に通してから実行する
    result = host.run()
    assert result.returncode == 0, result.stderr
    for name in CLIS:
        seen = host.recorded("path", name)
        assert seen.startswith(f"{host.home}/.local/bin:"), seen


def test_linux_leaves_chezmoi_managed_shell_profiles_untouched(host):
    # agy の実物のインストーラーは、PATH に ~/.local/bin があっても既存の rc ファイル (chezmoi の管理下) へ追記する。
    # 触られると、次の chezmoi apply が「最後に書いた状態から変わっている」と判断して止まりうる。HOME を使い捨てにして断つ
    before = host.rc_files()
    result = host.run()
    assert result.returncode == 0, result.stderr
    assert host.rc_files() == before
    assert host.cli("agy").exists(), "本体は本物の ~/.local/bin へ取り出す"
    assert host.recorded("home", "agy") != str(host.home), "agy のインストーラーは使い捨ての HOME で動く"
    assert host.recorded("home", "codex") == str(host.home), "codex は ~/.codex を本物の HOME に作る必要がある"


def test_linux_agy_leaves_no_staging_files_behind(host):
    # 使い捨ての HOME ごと消えるので、本物の HOME に ~/.cache/antigravity などの残骸が出ない
    result = host.run()
    assert result.returncode == 0, result.stderr
    leftovers = sorted(p.name for p in (host.home / ".local" / "bin").iterdir())
    assert leftovers == sorted(CLIS), leftovers


def test_linux_installers_run_under_a_time_limit():
    # インストーラー自身の通信には期限が無い。回線の不調で apply を止めないよう、外から打ち切る
    text = LINUX.read_text(encoding="utf-8")
    # agy (使い捨ての HOME)、copilot (PREFIX を固定)、codex の 3 経路
    assert text.count('timeout 600 "$2" "$3"') == len(CLIS)


def test_linux_ignores_windows_shims_that_wsl_adds_to_path():
    # WSL は Windows 側の PATH を足す。npm 版 codex の shim (/mnt/c/...) は Linux では動かないので、導入済みと数えない
    text = LINUX.read_text(encoding="utf-8")
    assert "/mnt/*) return 1" in text
    assert 'if is_installed "${name}"; then' in text


def test_linux_script_does_not_touch_shell_profiles():
    # PATH を先に通しておくので、codex のインストーラーが rc ファイルへ追記しない前提を崩さない。スクリプト自身も触らない
    # コメントの語に反応しないよう、コードの行だけを見る
    text = "\n".join(
        line for line in LINUX.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")
    )
    assert 'PATH="${HOME}/.local/bin:${PATH}"' in text
    assert "export CODEX_NON_INTERACTIVE=1" in text
    for rc in (".bashrc", ".zshrc", ".profile", ".bash_profile", ".zprofile"):
        assert rc not in text


def test_scripts_are_run_after_so_failures_are_retried():
    # run_once_ / run_onchange_ にすると、失敗を 0 で終えた回が成功として記録され、次の apply で走り直さない
    assert LINUX.name.startswith("run_after_")
    assert WINDOWS.name.startswith("run_after_")
    assert "set -euo pipefail" in LINUX.read_text(encoding="utf-8")


def test_windows_script_is_static_and_safe():
    raw = WINDOWS.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "Windows PowerShell 5.1 向けに UTF-8 BOM を付ける"
    # コメントの語に反応しないよう、コードの行だけを見る
    script = "\n".join(
        line for line in raw.decode("utf-8-sig").splitlines() if not line.lstrip().startswith("#")
    )
    assert "set-strictmode -version latest" in script.lower()
    # 取得し切ってから子プロセスで実行する。本体を Invoke-Expression へ流さない
    assert "Invoke-Expression" not in script
    assert "iex" not in script.split()
    assert "Invoke-WebRequest -UseBasicParsing -Uri $Cli.Url -OutFile $installer -TimeoutSec $fetchTimeoutSec" in script
    assert "'-File', \"`\"$installer`\"\"" in script, "-File のパスは空白を含みうるので二重引用符で囲む"
    assert "Invoke-CliInstaller -FilePath $hostExe -ArgumentList $argList" in script
    assert "Start-Process -FilePath $FilePath -ArgumentList $ArgumentList" in script
    # 終了コードで成否を見る。期限を超えたら止める
    assert "$null = $proc.Handle" in script
    assert "$proc.WaitForExit($installTimeoutMs)" in script
    assert "$proc.ExitCode -ne 0" in script
    # 公式インストーラーと、既定の配置先と、導入済みの判定
    for name, url in PS1_URLS.items():
        assert f"Name = '{name}'" in script
        assert f"Url = '{url}'" in script
    assert "BinDir = '%LOCALAPPDATA%\\agy\\bin'" in script
    # agy は PATH の追記と PowerShell プロファイルの別名の掃除もするので止める。codex は未知の引数を受けない
    assert "Args = @('--skip-path', '--skip-aliases')" in script
    assert "Exe = 'codex.exe'; Args = @() }" in script
    assert "+ @($Cli.Args)" in script
    assert "BinDir = '%LOCALAPPDATA%\\Programs\\OpenAI\\Codex\\bin'" in script
    assert "Get-Command $cli.Name -CommandType Application" in script
    # codex のインストーラーに最後の質問をさせない
    assert "$env:CODEX_NON_INTERACTIVE = '1'" in script
    # PATH は共通関数で保証する (setx / SetEnvironmentVariable は REG_EXPAND_SZ を降格させる)
    assert "Add-UserPathEntry -Path $cli.BinDir" in script
    assert "setx" not in script
    assert "SetEnvironmentVariable" not in script
    # 失敗は警告で終えて apply を止めない。対象の CLI が失敗しても次へ進む (catch は警告を出して continue)
    catch = re.search(r"Install-Cli -Cli \$cli\n\s*\} catch \{(.*?)\n\s*\}\n", script, re.DOTALL)
    assert catch is not None
    assert "Write-Warning" in catch.group(1)
    assert "continue" in catch.group(1)
    assert "exit " not in script, "exit で抜けると、後ろの CLI を導入しない"
    # User PATH の更新が失敗しても、後ろの CLI を続ける
    path_guard = re.search(
        r"try \{\n\s*\[void\]\(Add-UserPathEntry -Path \$cli\.BinDir\)\n\s*\} catch \{(.*?)\n\s*\}\n", script, re.DOTALL
    )
    assert path_guard is not None
    assert "Write-Warning" in path_guard.group(1)


def test_windows_copilot_uses_winget_only_when_missing():
    # WinGet 管理のバイナリだけを非対話で入れ、再適用で更新しない。
    script = _render(WINDOWS, {"chezmoi": {"username": "local"}, "work": False})
    guard = "if (-not (Get-Command copilot -CommandType Application -ErrorAction SilentlyContinue))"
    _, sep, install = script.partition(guard)
    assert sep
    assert "Get-Command winget -CommandType Application" in install
    assert "Invoke-CliInstaller -FilePath $winget.Source" in install
    assert "'install', '--id', 'GitHub.Copilot', '--exact', '--source', 'winget'" in install
    assert {"'--no-upgrade'", "'--disable-interactivity'"} <= set(install.replace(",", "").split())
    assert install.index("GitHub.Copilot") < install.index("Update-PathFromEnvironment") < install.index(guard)
    assert "Write-Warning" in install
