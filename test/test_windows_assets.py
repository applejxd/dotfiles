import ast
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_winget_installer_uses_supported_detection_and_package_ids():
    script = (
        ROOT
        / "home"
        / ".chezmoiscripts"
        / "300_windows"
        / "310_packages"
        / "run_once_before_310_winget.ps1.tmpl"
    ).read_text(encoding="utf-8-sig")

    assert "--output json" not in script
    assert "winst Microsoft.PowerShell -CheckCommand pwsh" in script
    # Keyhac v2 は msstore の ID で入れる (msstore は制約のある環境で遅いので applejxd のみ)
    assert "winst 9P8H1PG6PRHH --source msstore" in script
    assert 'applejxd$" .chezmoi.username' in script
    # mise 自体は 313_mise が公式 mise.run/powershell で ~/.local/bin に導入・更新するため winget からは外す
    for moved in ("jdx.mise", "OpenJS.NodeJS", "astral-sh.uv", "junegunn.fzf", "jqlang.jq"):
        assert moved not in script, moved
    assert "winst Bitwarden.CLI" in script
    # Gemini デスクトップ版 (nullsoft・user scope) は applejxd (自宅) の枠だけ。Gemini CLI は winget に配布が無い
    assert "winst Google.GeminiDesktop" in script.split('applejxd$" .chezmoi.username', 1)[1]
    # プロファイルから参照していないモジュールは導入しない。posh-git は、interactive.ps1 の git の Tab 補完が読む
    interactive = (ROOT / "home/dot_config/powershell/commands/interactive.ps1").read_text(encoding="utf-8-sig")
    assert "Install-ModuleIfMissing posh-git" in script
    assert "Import-Module posh-git" in interactive


def test_zero_byte_windows_targets_use_empty_attribute():
    source_paths = [
        "home/AppData/Local/Microsoft/PowerToys/NewPlus/Template/cpp/src/empty_main.cpp",
        "home/AppData/Roaming/Keypirinha/User/empty_command.ini",
        "home/AppData/Roaming/Keypirinha/User/empty_everything.ini",
        "home/AppData/Roaming/Keypirinha/User/empty_filebrowser.ini",
        "home/AppData/Roaming/Keypirinha/User/empty_repos.ini",
        "home/AppData/Roaming/Keypirinha/User/empty_snippets.ini",
        "home/AppData/Roaming/Keypirinha/User/empty_taskswitcher.ini",
        "home/AppData/Roaming/Keypirinha/User/empty_terminal-profiles.ini",
        "home/AppData/Roaming/Keypirinha/User/empty_url.ini",
    ]

    for source_path in source_paths:
        path = ROOT / source_path
        assert path.is_file()
        assert path.stat().st_size == 0


def test_vscode_extensions_are_not_installed_by_chezmoi():
    """拡張は Settings Sync が正本 (docs/spec/dev-environment.md#vs-code-の拡張)。復活させない。"""
    scripts = ROOT / "home" / ".chezmoiscripts"
    assert not (scripts / "300_windows" / "run_once_after_340_vscode.ps1").exists()
    assert not (
        scripts / "100_linux" / "110_native" / "run_once_after_112_vscode_extensions.sh.tmpl"
    ).exists()
    # 別名で復活しても検出する。例外は coding-test プロファイルへ WSL 拡張を入れる 347 だけ
    allowed = {"run_after_347_vscode_coding_test.ps1.tmpl"}
    offenders = sorted(
        path.name
        for path in scripts.rglob("*")
        if path.is_file()
        and path.name not in allowed
        and "--install-extension" in path.read_text(encoding="utf-8-sig", errors="ignore")
    )
    assert offenders == []


ADMIN_SCRIPT = (
    ROOT / "home/.chezmoiscripts/300_windows/310_packages/run_once_before_309_admin.ps1.tmpl"
)


def test_admin_steps_are_consolidated_into_one_elevation():
    script = ADMIN_SCRIPT.read_text(encoding="utf-8-sig")

    # 昇格は 309 と、新しい鍵のときだけの 348 (指紋の記録で通常は出ない)。ほかの chezmoi スクリプトは自前で昇格しない
    assert script.count("'RunAs'") == 1
    key_script = ROOT / "home/.chezmoiscripts/300_windows/run_after_348_authorized_keys.ps1.tmpl"
    assert key_script.read_text(encoding="utf-8-sig").count("'RunAs'") == 1
    for path in (ROOT / "home" / ".chezmoiscripts" / "300_windows").rglob("*"):
        if path.is_file() and path not in (ADMIN_SCRIPT, key_script):
            assert "RunAs" not in path.read_text(encoding="utf-8-sig").replace("Runas", "RunAs"), (
                path
            )
    # 昇格子の終了を待ち、終了コードを検証する
    assert "Wait         = $true" in script and "PassThru     = $true" in script
    assert "$process.ExitCode -ne 0" in script
    assert "UAC" in script
    # 実行前に SHA-256 を照合し、メモリ上のテキストを実行する
    assert "-EncodedCommand" in script and "SHA256" in script
    assert "[Text.Encoding]::Unicode" in script
    # 許可リストの外・重複は昇格子が拒否する
    assert "exit 2" in script
    for key in (
        "Chocolatey",
        "chocolateygui",
        "Keypirinha",
        "WinSCP",
        "VSCode",
        "LongPaths",
        "RDP",
    ):
        assert f"'{key}'" in script
    # 昇格子はユーザープロファイルに書かない
    assert "HKCU:" not in script and "$env:APPDATA" not in script


def test_admin_setup_rdp_never_opens_public_profile():
    script = ADMIN_SCRIPT.read_text(encoding="utf-8-sig")

    assert "Set-NetFirewallRule -Name $name -Profile Domain, Private -Enabled True" in script
    assert "-PolicyStore ActiveStore" in script
    assert "($profileBits -band 4) -ne 0" in script
    # Shadow 規則と Remote Desktop Users は触らない
    assert "Shadow-In" not in script.replace("Shadow rule", "")
    assert "Add-LocalGroupMember" not in script


def test_admin_setup_rdp_locks_japanese_keyboard_layout():
    script = ADMIN_SCRIPT.read_text(encoding="utf-8-sig")

    assert "Test-RdpKeyboardLayoutConfigured" in script
    assert "IgnoreRemoteKeyboardLayout" in script
    assert "KBD106.DLL" in script
    # 日本語キーボード定義 (00000411 + kbd106.dll) が無い環境を壊さない
    assert r"Keyboard Layouts\00000411" in script
    assert "'kbd106.dll'" in script
    assert "Test-Path -LiteralPath $kbd106Path -PathType Leaf" in script


def test_keyboard_toggle_disables_alt_shift_in_hkcu_only():
    script = (
        ROOT
        / "home/.chezmoiscripts/300_windows/320_regkey/run_after_325_keyboard_toggle.ps1"
    ).read_text(encoding="utf-8-sig")

    assert r"HKCU:\Keyboard Layout\Toggle" in script
    assert "'Hotkey', 'Language Hotkey'" in script
    assert "-Value '3'" in script
    assert "HKLM:" not in script


def test_admin_setup_explains_winscp_recovery():
    script = ADMIN_SCRIPT.read_text(encoding="utf-8-sig")

    assert "winget list --id WinSCP.WinSCP" in script
    assert "rerun `chezmoi apply`" in script


def test_pwgen_uses_cryptographic_randomness():
    script = (ROOT / "home/dot_config/powershell/commands/pwgen.ps1").read_text(
        encoding="utf-8-sig"
    )

    assert "RandomNumberGenerator" in script
    assert "Get-Random" not in script
    assert "Write-Output $passwords" in script
    assert "if (-not $NoNumerals)" in script


def test_windows_shell_helpers_handle_selection_safely():
    commands = ROOT / "home/dot_config/powershell/commands"
    docker = (commands / "docker.ps1").read_text(encoding="utf-8-sig")
    wsl = (commands / "wsl.ps1").read_text(encoding="utf-8-sig")

    assert "$fine_name" not in docker
    assert "docker compose" in docker
    assert "--format" in docker
    assert "IsNullOrWhiteSpace" in docker
    assert "Get-OnlineWslDistros" in wsl
    assert "$Matches[1] -ne 'NAME'" in wsl
    assert "$uid = [int]" in wsl


def test_ssh_exe_on_path_is_git_for_windows_openssh(tmp_path: Path):
    """Windows 標準の ssh (9.5) は耐量子の鍵交換を持たないので、PATH の ssh.exe を Git 同梱にする。

    PowerShell 以外のアプリ (T3 Code など) はプロファイルを非対話で読んで PATH を組むので、alias では届かない。
    """
    powershell_dir = ROOT / "home/dot_config/powershell"
    path_script = powershell_dir / "git-ssh-path.ps1"
    shim_script = ROOT / "home/.chezmoiscripts/300_windows/run_after_346_git_ssh_shim.ps1"
    for script in (path_script, shim_script):
        assert script.read_bytes().startswith(b"\xef\xbb\xbf"), script.name

    profile = (powershell_dir / "profile.ps1.tmpl").read_text(encoding="utf-8-sig")
    call = "\nAdd-GitSshPathEntry\n"
    assert profile.count(call) == 1
    # 非対話でも足し、重複を畳む前に足す。会社 PC でも使うので、機の種類で分岐しない
    assert profile.index(call) < profile.index("\nRemove-DuplicateEnvPathEntry\n") < profile.index("[Console]::IsInputRedirected")
    assert "is-work" not in profile[: profile.index(call)]

    path_code = path_script.read_text(encoding="utf-8-sig")
    shim_code = shim_script.read_text(encoding="utf-8-sig")
    # `Git\usr\bin` を PATH に足すと、find.exe / sort.exe などが隠れる
    assert '$env:Path = "$directory;$env:Path"' in path_code
    assert "'.local', 'share', 'git-ssh-shim'" in path_code
    # 自作のバイナリを作らず、scoop の標準の shim を使う。鍵の管理系は Windows 標準のまま
    assert "'supporting', 'shims', 'kiennq', 'shim.exe'" in shim_code and "Add-Type" not in shim_code
    assert "foreach ($name in 'scp', 'sftp', 'ssh')" in shim_code

    candidates = [shutil.which("pwsh")]
    if sys.platform == "win32":
        candidates.append(shutil.which("powershell"))
    # 置きだけあって起動できない pwsh (版を選んでいない shim など) は、無いものとして扱う
    shells = [
        exe for exe in candidates
        if exe and subprocess.run(
            [exe, "-NoProfile", "-Command", "exit 0"], capture_output=True, timeout=120
        ).returncode == 0
    ]
    if sys.platform == "win32":
        assert shells, "PowerShell が見つかりません"

    windows = sys.platform == "win32"
    for index, exe in enumerate(shells):
        root = tmp_path / str(index)
        template = root / "scoop/apps/scoop/current/supporting/shims/kiennq/shim.exe"
        template.parent.mkdir(parents=True)
        template.write_bytes(b"shim-v1")
        installer = root / "installer.ps1"
        installer.write_bytes(shim_script.read_bytes())

        env = dict(os.environ, USERPROFILE=str(root / "home"), SCOOP=str(root / "scoop"))
        env.pop("DOTFILES_GIT_SSH", None)
        if windows:
            # 実物の Git (マシン全体かユーザー単位。CI の windows ランナーにもある) で、KEX の確認まで通す
            git_bins = [
                Path(os.environ["PROGRAMFILES"]) / "Git/usr/bin",
                Path(os.environ["LOCALAPPDATA"]) / "Programs/Git/usr/bin",
            ]
        else:
            env.update(ProgramFiles=str(root / "pf"), LOCALAPPDATA=str(root / "local"))
            git_bins = [root / "local/Programs/Git/usr/bin"]
            _fake_git_openssh(root / "pf/Git/usr/bin", "curve25519-sha256")
            _fake_git_openssh(git_bins[0], "mlkem768x25519-sha256")

        def run(script: Path, exe: str = exe, env: dict[str, str] = env) -> list[str]:
            result = subprocess.run(
                [exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=120,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            return result.stdout.splitlines()

        directory = root / "home/.local/share/git-ssh-shim"
        # マシン全体の Git が古くても、ユーザー単位の Git が耐量子対応ならそちらを選ぶ
        run(installer)
        names = ["scp.exe", "scp.shim", "sftp.exe", "sftp.shim", "ssh.exe", "ssh.shim"]
        assert sorted(entry.name for entry in directory.iterdir()) == names

        def config(name: str, directory: Path = directory) -> bytes:
            return (directory / f"{name}.shim").read_bytes()

        git_bin = Path(config("ssh").decode().split('"')[1]).parent
        assert git_bin in git_bins, git_bin
        for name in ("ssh", "scp", "sftp"):
            assert (directory / f"{name}.exe").read_bytes() == b"shim-v1"
            # shim は先頭のバイトからキー名を読むので、BOM を付けない
            assert config(name) == f'path = "{git_bin / f"{name}.exe"}"\r\n'.encode()
        # 既にある中継の実行ファイルは書き換えない (使用中でありうる)。中継先だけを直す
        template.write_bytes(b"shim-v2")
        expected = config("ssh")
        (directory / "ssh.shim").write_text('path = "old"\n', encoding="utf-8")
        run(installer)
        assert (directory / "ssh.exe").read_bytes() == b"shim-v1" and config("ssh") == expected

        probe = root / "probe.ps1"
        probe.write_text(
            f". '{path_script}'\n"
            "$env:Path = 'one;two'\n"
            "Add-GitSshPathEntry\n"
            '"added=$env:Path"\n'
            # 親から引き継いだ分も外れる
            "$env:DOTFILES_GIT_SSH = '0'; Add-GitSshPathEntry\n"
            '"optout=$env:Path"\n'
            "$env:DOTFILES_GIT_SSH = $null; Add-GitSshPathEntry\n"
            f"[System.IO.File]::WriteAllText('{directory / 'ssh.shim'}', 'path = \"missing\"')\n"
            "Add-GitSshPathEntry\n"
            '"nogit=$env:Path"\n',
            encoding="utf-8-sig",
        )
        lines = run(probe)
        assert f"added={directory};one;two" in lines, lines
        assert "optout=one;two" in lines and "nogit=one;two" in lines, lines

        # 配置に失敗しても `chezmoi apply` を止めず、中継先の無い実行ファイルを残さない
        broken = root / "broken"
        blocked = broken / ".local/share/git-ssh-shim/scp.shim.new"
        blocked.mkdir(parents=True)
        run(installer, env=dict(env, USERPROFILE=str(broken)))
        assert [entry.name for entry in blocked.parent.iterdir()] == ["scp.shim.new"]
        # 置き場そのものを作れなくても同じ
        (root / "file").write_bytes(b"")
        run(installer, env=dict(env, USERPROFILE=str(root / "file")))

        if not windows:
            # 耐量子対応の Git が無ければ何も作らない
            old = root / "old"
            run(installer, env=dict(env, USERPROFILE=str(old), LOCALAPPDATA=str(root / "none")))
            assert not old.exists()
            # 既定外の場所の Git は、PATH の <root>/cmd/git.exe から見つける。cmd の下でない git.exe は先にあっても使わない
            custom, decoy = root / "custom", root / "decoy"
            for git_root, directory_name in ((custom, "cmd"), (decoy, "shims")):
                _fake_git_openssh(git_root / "usr/bin", "mlkem768x25519-sha256")
                (git_root / directory_name).mkdir()
                (git_root / directory_name / "git.exe").write_text("#!/bin/sh\n", encoding="utf-8")
                (git_root / directory_name / "git.exe").chmod(0o755)
            path = os.pathsep.join([str(decoy / "shims"), str(custom / "cmd"), env["PATH"]])
            run(installer, env=dict(env, USERPROFILE=str(old), LOCALAPPDATA=str(root / "none"), PATH=path))
            found = (old / ".local/share/git-ssh-shim/ssh.shim").read_text(encoding="utf-8")
            assert str(custom / "usr/bin/ssh.exe") in found, found
            # 起動済みのシェルは中継を PATH に持つので、対応する Git が無くなっても作成済みの中継は壊さない
            run(installer)
            kept = config("ssh")
            _fake_git_openssh(git_bin, "curve25519-sha256")
            run(installer)
            assert (directory / "ssh.exe").exists() and config("ssh") == kept


def _fake_git_openssh(git_bin: Path, kex: str) -> None:
    """`ssh -Q kex` に答える偽の Git 同梱 OpenSSH (Windows 以外の pwsh が実行する)。"""
    git_bin.mkdir(parents=True, exist_ok=True)
    for name in ("ssh", "scp", "sftp", "ssh-add", "find"):
        tool = git_bin / f"{name}.exe"
        tool.write_text(f"#!/bin/sh\necho {kex}\n", encoding="utf-8")
        tool.chmod(0o755)


PROFILE_LOADER_INCLUDE = '{{ includeTemplate "powershell/profile-loader.ps1" . | trim }}'


def test_profile_loaders_only_dot_source_the_shared_profile():
    """Documents 配下はローダーに保ち、実体は ~/.config/powershell に置く。"""
    template = (ROOT / "home/.chezmoitemplates/powershell/profile-loader.ps1").read_text(
        encoding="utf-8"
    )
    # PowerShell の $HOME は HOMEDRIVE+HOMEPATH 由来で、ドメイン参加機では
    # chezmoi の ~ (%USERPROFILE%) と一致しないことがある
    assert "$HOME" not in strip_comments(template)
    assert '. "{{ .chezmoi.homeDir }}/.config/powershell/profile.ps1"' in template
    for host_directory in ("PowerShell", "WindowsPowerShell"):
        loader_directory = ROOT / "home" / "Documents" / host_directory
        assert not (loader_directory / "profile.ps1").exists()
        loader = (loader_directory / "profile.ps1.tmpl").read_text(encoding="utf-8-sig")
        # 本文は run_after_345 と共有し、Documents 側に独自のコードを持たない
        assert loader == PROFILE_LOADER_INCLUDE + "\n"


def test_powershell_profile_activates_mise():
    profile = (ROOT / "home/dot_config/powershell/profile.ps1.tmpl").read_text(encoding="utf-8-sig")

    assert "activate pwsh --shims" in profile
    assert "$LASTEXITCODE -ne 0" in profile
    assert "[Console]::OutputEncoding = $utf8NoBom" in profile
    assert '{{ includeTemplate "powershell/git-config-env.ps1" }}' in profile


INTERACTIVE_GUARD = "$startupIsNonInteractive -and -not $startupKeepsRunning"


def strip_comments(script: str) -> str:
    """行頭コメントを除いたコードだけを返す（説明文での誤検知を避けるため）。

    行内の ``#`` では切らない。文字列や正規表現に ``#`` を含むコード行を
    黙って読み飛ばし、検査が無効化されるのを避けるため。
    """
    return "\n".join("" if line.lstrip().startswith("#") else line for line in script.splitlines())


def split_at_interactive_guard(profile: str) -> tuple[str, str]:
    guard = profile.split(INTERACTIVE_GUARD, 1)
    assert len(guard) == 2, "対話ガードが見つからない"
    head, tail = guard
    # ガード自体の条件式とその閉じ括弧までは head に含めない
    return head, tail


def test_powershell_profile_skips_interactive_setup_when_not_interactive():
    """AllHosts プロファイルは非対話起動でも読まれるため、対話部分を分離する。"""
    profile = (ROOT / "home/dot_config/powershell/profile.ps1.tmpl").read_text(encoding="utf-8-sig")

    # stdio のリダイレクトに加えて、起動引数でも非対話を判定する
    assert "[Console]::IsInputRedirected" in profile
    assert "[Environment]::GetCommandLineArgs()" in profile
    assert "'noexit'.StartsWith($switchName)" in profile

    head, tail = (strip_comments(part) for part in split_at_interactive_guard(profile))
    # プロンプト・キーバインド・モジュール読み込みは対話時のみ
    for interactive_only in ("oh-my-posh init", "Set-PSReadLine", "Register-EngineEvent"):
        assert interactive_only not in head
        assert interactive_only in tail


def test_powershell_profile_avoids_slow_cmdlets_before_the_interactive_guard():
    """Management / Utility の初回読み込みと Get-Command の探索は各 0.25 秒かかる。"""
    profile = (ROOT / "home/dot_config/powershell/profile.ps1.tmpl").read_text(encoding="utf-8-sig")
    template = (ROOT / "home/.chezmoitemplates/powershell/git-config-env.ps1").read_text(
        encoding="utf-8-sig"
    )
    cache = (ROOT / "home/dot_config/powershell/cache.ps1").read_text(encoding="utf-8-sig")
    scoop_path = (ROOT / "home/dot_config/powershell/scoop-path.ps1").read_text(encoding="utf-8-sig")
    head = strip_comments(split_at_interactive_guard(profile)[0] + template + cache + scoop_path)

    for slow in ("New-Object", "Join-Path", "Set-Alias", "Test-Path", "Get-Item ", "Get-Content"):
        assert slow not in head, slow


def test_init_cache_is_dot_sourced_at_the_top_level():
    """関数の中で dot-source すると、定義がその関数のスコープに閉じてしまう。"""
    profile = (ROOT / "home/dot_config/powershell/profile.ps1.tmpl").read_text(encoding="utf-8-sig")
    head = split_at_interactive_guard(profile)[0]

    dot_source = re.search(r'^\. "\$PSScriptRoot/cache\.ps1"$', head, re.MULTILINE)
    assert dot_source, "cache.ps1 をトップレベルで読み込んでいない"
    assert dot_source.start() < profile.index("Get-CachedInitScript -Name")


def test_powershell_init_cache_returns_before_running_command_discovery():
    """キャッシュが有効な間は Get-Command のコマンド探索を走らせない。"""
    cache = (ROOT / "home/dot_config/powershell/cache.ps1").read_text(encoding="utf-8-sig")
    body = strip_comments(cache).split("function Get-CachedInitScript", 1)[1]

    cache_hit = body.index("return $cacheFile")
    discovery = body.index("Get-Command $CommandName")
    assert cache_hit < discovery


def test_powershell_init_cache_is_written_with_a_bom():
    """Windows PowerShell 5.1 は BOM の無い .ps1 を ANSI として読むため。"""
    profile = (ROOT / "home/dot_config/powershell/profile.ps1.tmpl").read_text(encoding="utf-8-sig")
    cache = (ROOT / "home/dot_config/powershell/cache.ps1").read_text(encoding="utf-8-sig")

    assert "$utf8WithBom = [System.Text.UTF8Encoding]::new($true)" in cache
    for call in re.findall(r"\[System\.IO\.File\]::WriteAllText\([^)]*\)", profile + cache):
        assert "$utf8WithBom" in call, call


def test_powershell_init_cache_failure_does_not_skip_activation():
    """キャッシュは最適化であり、保存に失敗しても生成済みの内容を使う。"""
    cache = (ROOT / "home/dot_config/powershell/cache.ps1").read_text(encoding="utf-8-sig")

    assert "Failed to store the $Name init cache" in cache
    assert "return $tempFile" in cache
    # 本体の設置に成功した後の stamp 書き込み失敗で activate を落とさない
    assert "Failed to store the $Name cache stamp" in cache
    # 別シェルが書き換え中の stamp は読めないことがある。起動時エラーにしない
    assert "$stamp = [System.IO.File]::ReadAllText($stampFile)" in cache
    read_guard = cache.split("$stamp = [System.IO.File]::ReadAllText($stampFile)", 1)[0]
    assert read_guard.rstrip().endswith("try {")
    # dot-source は .ps1 以外を Application として扱い、実行せずに開こうとする
    assert '"$Name.$PID.tmp.ps1"' in cache
    assert '"$Name.*.tmp.ps1"' in cache
    # 同時起動した別プロセスの書き込み中ファイルを消さない
    assert "[DateTime]::UtcNow.AddHours(-1)" in cache
    # LOCALAPPDATA 未定義時に相対パスのキャッシュを作らない
    assert "[Environment]::GetFolderPath('LocalApplicationData')" in cache


def test_oh_my_posh_init_is_not_cached():
    """oh-my-posh はテーマ設定をセッション ID に紐付けるため init はキャッシュ不可。

    キャッシュした init を別セッションで読み込むと、oh-my-posh が採番していない
    ID になり設定を引けず、既定テーマに戻る。実際のテーマは
    test_powershell_interactive.py::test_deployed_profile_in_interactive_terminal
    がレンダリング結果で検証する。
    """
    profile = (ROOT / "home/dot_config/powershell/profile.ps1.tmpl").read_text(encoding="utf-8-sig")
    cache = (ROOT / "home/dot_config/powershell/cache.ps1").read_text(encoding="utf-8-sig")

    assert "POSH_SESSION_ID" not in profile + cache
    assert "function Get-CachedInitScript" in cache
    assert "-Name 'oh-my-posh'" not in profile
    assert profile.count("Get-CachedInitScript -Name") == 1


def test_cached_init_scripts_have_a_direct_fallback():
    """キャッシュ本体が掴まれていても dot-source は失敗する。退避経路を持つ。"""
    profile = (ROOT / "home/dot_config/powershell/profile.ps1.tmpl").read_text(encoding="utf-8-sig")

    assert "Cached mise activation failed; running mise directly" in profile
    # Invoke-Expression は空文字を受け付けない (ValidateNotNullOrEmpty)
    for call in re.findall(r"Invoke-Expression [^\n]*", strip_comments(profile)):
        assert re.fullmatch(r"Invoke-Expression \$\w+", call), call
    assert profile.count("[string]::IsNullOrWhiteSpace($miseActivation)") == 1
    assert profile.count("[string]::IsNullOrWhiteSpace($poshActivation)") == 1
    # dot-source は try/catch の中にある
    assert profile.count(". $miseInit") == 1
    head = profile.split(". $miseInit", 1)[0]
    assert head.rstrip().endswith("try {")


def test_startup_detection_covers_positional_script_arguments():
    """`pwsh script.ps1` は -File が現れないため、位置引数も見る必要がある。"""
    profile = (ROOT / "home/dot_config/powershell/profile.ps1.tmpl").read_text(encoding="utf-8-sig")

    assert "$argument.EndsWith('.ps1', [StringComparison]::OrdinalIgnoreCase)" in profile


def test_powershell_path_updates_are_idempotent():
    """mise の activate は毎回 PATH を先頭へ足すため、重複の除去が必要。"""
    profile = (ROOT / "home/dot_config/powershell/profile.ps1.tmpl").read_text(encoding="utf-8-sig")

    assert "function Add-EnvPathEntry" in profile
    assert "function Remove-DuplicateEnvPathEntry" in profile
    assert "$env:Path +=" not in profile


def test_vim_calls_the_git_for_windows_binary_directly():
    """scoop の shim は `current` の junction を通り、ssh (sshd の RedirectionGuard) では辿れない。

    Git for Windows 同梱の vim を直接呼ぶ。対話時だけの定義で、無ければ定義しない
    (scoop の gow の vim 7.4 は、この .vimrc の signcolumn などを解釈できない)。
    """
    profile = (ROOT / "home/dot_config/powershell/profile.ps1.tmpl").read_text(encoding="utf-8-sig")
    git_vim = r'"$env:ProgramFiles\Git\usr\bin\vim.exe"'

    head, tail = split_at_interactive_guard(profile)
    assert "function vim" not in head
    code = strip_comments(tail)
    assert f"[System.IO.File]::Exists({git_vim})" in code
    assert "function vim {" in code
    # 関数は既定では標準入力を子プロセスへ引き継がない
    assert "$MyInvocation.ExpectingInput" in code
    assert f"$input | & {git_vim} @args" in code


def test_scoop_junctions_are_replaced_by_their_targets_only_over_ssh():
    """sshd は RedirectionGuard を有効にし、scoop の `current` (junction) を辿れない。

    実体のバージョンのディレクトリを PATH の shims の直前へ足す。ssh のときだけ読み込み、
    ローカルの起動の時間を増やさない。挙動は test_powershell_interactive.py が検証する。
    """
    profile = (ROOT / "home/dot_config/powershell/profile.ps1.tmpl").read_text(encoding="utf-8-sig")
    scoop_path = strip_comments(
        (ROOT / "home/dot_config/powershell/scoop-path.ps1").read_text(encoding="utf-8-sig")
    )

    head = split_at_interactive_guard(profile)[0]
    assert "if ($env:SSH_CONNECTION) {" in head
    assert '. "$PSScriptRoot/scoop-path.ps1"' in head
    assert "Add-ScoopRealPathEntry" in head
    # uv の管理 Python (junction 経由) は ssh で動かないので、システムの Python だけを使う。利用者の指定は上書きしない
    assert "if (-not $env:UV_PYTHON_PREFERENCE) {" in head
    assert "$env:UV_PYTHON_PREFERENCE = 'only-system'" in head
    assert head.index("Add-ScoopRealPathEntry") < head.index("\nRemove-DuplicateEnvPathEntry\n")
    # 定義はローカルの起動では読まない (dot-source は ssh のときだけ)
    assert "function Add-ScoopRealPathEntry" not in profile
    # ResolveLinkTarget は .NET 6+ (PowerShell 7.2 以降)。無ければ何もしない
    assert "[System.IO.Directory].GetMethod('ResolveLinkTarget')" in scoop_path
    # PATH の `current` は、その位置で実体へ置き換える (解決の順を変えない)。
    # shim の指す先だけを、shims の直前へ足す。壊れた junction (実体が無い) は対象にしない
    assert "$entries.InsertRange($shimsIndex, $shimDirectories)" in scoop_path
    assert "[System.IO.Directory]::Exists($target.FullName)" in scoop_path
    assert "*.shim" in scoop_path
    assert "ExpandEnvironmentVariables" in scoop_path
    # 失敗しても起動を止めない (PATH は変えず警告する)
    assert "Failed to resolve the scoop junctions" in scoop_path


def test_redirection_guard_helper_enables_the_policy_in_its_own_process():
    script = (ROOT / "scripts/windows/run-with-redirection-guard.ps1").read_text(encoding="utf-8-sig")
    code = strip_comments(script)

    assert "SetProcessMitigationPolicy(16, ref flags" in code
    assert "[RedirectionGuard]::Enable()" in code
    # 子の引数 (-Command・-Verbose など) を奪わないよう、param を持たず $args で受ける
    assert "param(" not in code
    assert "$args" in code
    assert "exit $LASTEXITCODE" in code
    # 保護を有効にできない OS は、明示的な終了コードで知らせる (試験はこれで skip する)
    assert "exit 125" in code


def test_pbcopy_forwards_pipeline_input():
    """エイリアスと違い、関数は標準入力を子プロセスへ引き継がない。"""
    profile = (ROOT / "home/dot_config/powershell/profile.ps1.tmpl").read_text(encoding="utf-8-sig")

    assert "function pbcopy { $input | clip.exe }" in profile


def test_powershell_init_cache_is_keyed_on_the_executable():
    """ツールを更新したらキャッシュを作り直す。"""
    cache = (ROOT / "home/dot_config/powershell/cache.ps1").read_text(encoding="utf-8-sig")

    assert "$executable.FullName" in cache
    assert "$executable.Length" in cache
    assert "$executable.LastWriteTimeUtc.Ticks" in cache


def test_fzf_key_handlers_are_registered_from_a_single_place():
    """OnIdle の登録はプロファイル側 1 箇所に集約する。"""
    fzf = (ROOT / "home/dot_config/powershell/commands/fzf.ps1").read_text(encoding="utf-8-sig")
    profile = (ROOT / "home/dot_config/powershell/profile.ps1.tmpl").read_text(encoding="utf-8-sig")
    cache = (ROOT / "home/dot_config/powershell/cache.ps1").read_text(encoding="utf-8-sig")

    assert "Register-EngineEvent" not in fzf
    assert "function Register-FzfKeyHandler" in fzf
    assert profile.count("Register-EngineEvent") == 1
    assert "Register-FzfKeyHandler" in profile
    # 失敗を握り潰さない
    assert "-ErrorAction SilentlyContinue" not in profile + cache


def test_slow_modules_are_not_imported_from_the_startup_idle_event():
    """OnIdle の action は PSReadLine の入力ループと同じスレッドで走り、その間は打鍵が反映されない。

    実測 (docs/research/shell/powershell-slow-2026-11.md): PSFzf・Chocolatey・ZLocation を
    まとめて読むと、最初のプロンプトの後に約 0.8 秒、打鍵が止まった。0.2 秒以上かかる
    PSFzf と Chocolatey は、使うときまで読み込まない仮の定義にする。
    """
    profile = (ROOT / "home/dot_config/powershell/profile.ps1.tmpl").read_text(encoding="utf-8-sig")
    fzf = (ROOT / "home/dot_config/powershell/commands/fzf.ps1").read_text(encoding="utf-8-sig")
    choco = (ROOT / "home/dot_config/powershell/commands/chocolatey.ps1").read_text(
        encoding="utf-8-sig"
    )

    action = strip_comments(profile.split("Register-EngineEvent", 1)[1])
    assert "Import-Module ZLocation" in action
    for slow in ("PSFzf", "hocolatey"):
        assert slow not in action, slow
    # 仮の定義は、起動時 (idle の前) に登録する
    assert profile.index("Register-PsFzfLazyKeyHandler") < profile.index("Register-EngineEvent")
    assert profile.index("Register-ChocolateyLazyProfile") < profile.index("Register-EngineEvent")
    assert '. "$PSScriptRoot/commands/chocolatey.ps1"' in profile

    # PSFzf: 初めて押されたときに読み込み、本物の割り当てへ差し替えてから処理を続ける
    assert profile.count("Register-PsFzfLazyKeyHandler") == 1
    assert "-BriefDescription 'PSFzf (lazy)'" in fzf
    assert "Invoke-FzfPsReadlineHandlerProvider" in fzf
    assert "Invoke-FzfPsReadlineHandlerHistory" in fzf
    assert "Set-PsFzfOption -PSReadlineChordProvider 'Ctrl+t' -PSReadlineChordReverseHistory 'Ctrl+r'" in fzf
    # Chocolatey: refreshenv と choco の補完を、使われたときに読み込む
    assert "function global:refreshenv" in choco
    assert "Register-ArgumentCompleter -Native -CommandName choco" in choco
    assert "Update-SessionEnvironment" in choco
    assert "CompleteInput" in choco
    # プロファイルの再読み込みで、読み込み済みの本物の補完を仮の補完で上書きしない。
    # 仮の補完は -Force で本物を登録し直す (無いと自分自身へ戻って止まらなくなる)
    assert "if (Get-Module chocolateyProfile) {" in choco
    assert "chocolateyProfile.psm1\" -Scope Global -Force -ErrorAction Stop" in choco
    # PSFzf を読み込めないときは、警告して標準の割り当てへ戻す
    assert "-Chord 'Ctrl+r' -Function ReverseSearchHistory" in fzf
    assert "-Chord 'Ctrl+t' -Function SwapCharacters" in fzf


def test_oh_my_posh_streaming_is_enabled_by_the_theme_for_powershell_core_only():
    """streaming は常駐の oh-my-posh serve を使い、プロンプトごとのプロセス起動を省く。

    対応は PowerShell 6+ の ConsoleHost だけ。5.1 は常駐でなくプロンプトごとの起動になり遅く
    (実測: docs/research/shell/powershell-slow-2026-11.md)、PSES (VS Code の PowerShell 拡張) は
    idle の処理が並行して走り不具合になる (公式 docs)。無効化の環境変数は init の間だけ立てる。
    """
    profile = (ROOT / "home/dot_config/powershell/profile.ps1.tmpl").read_text(encoding="utf-8-sig")
    theme = json.loads(
        (ROOT / "home/dot_config/powershell/themes/pure.omp.json").read_text(encoding="utf-8-sig")
    )

    assert theme["streaming"] == 100
    code = strip_comments(profile)
    assert "$PSVersionTable.PSVersion.Major -lt 6" in code
    assert "$Host.Name -ne 'ConsoleHost'" in code
    assert "SetEnvironmentVariable('POSH_DISABLE_STREAMING', '1')" in code
    # Windows PowerShell 5.1 は `$env:X = ''` で変数を削除してしまうため、値は '1' にする。
    # 戻すときは 7 でも変数が消える [NullString]::Value を使う (`$null` は空文字になる)
    assert "SetEnvironmentVariable('POSH_DISABLE_STREAMING', [NullString]::Value)" in code
    # 利用者が自分で立てている変数には触れない
    assert "$null -eq [Environment]::GetEnvironmentVariable('POSH_DISABLE_STREAMING')" in code
    assert code.index("SetEnvironmentVariable('POSH_DISABLE_STREAMING', '1')") < code.index(
        "init pwsh --config"
    )
    # Enter 後もパス表示行を残すため transient prompt は常に無効にする。
    # - v30+ (v33 系含む): init が `$global:_ompTransientPrompt` を定義するため `$false` にする
    #   (streaming の状態更新や FTCS マークを担うハンドラ自体は残す)
    # - 非 streaming な旧版 (v29 以前): `$global:_ompTransientPrompt` 未定義のときだけ
    #   Enter / Ctrl+c の oh-my-posh ハンドラを標準へ戻す
    # Enter のハンドラは init が足すもので、-EditMode は割り当てを初期化するため、
    # キーバインドの設定は init より前に置く (後だとハンドラが消え、streaming の再描画が止まる)
    # init が途中で失敗しても無効化の変数を子へ残さない。変数が無くても StrictMode で落ちない
    assert "} finally {" in code
    remove_flag = "Remove-Variable -Name _ompTransientPrompt -Scope Global -ErrorAction Ignore"
    assert remove_flag in code
    assert (
        code.index("init pwsh --config")
        < code.index(remove_flag)
        < code.index("Invoke-Expression $poshActivation")
        < code.index("} finally {")
    )
    flag_check = (
        "$poshHasTransientFlag = $null -ne "
        "(Get-Variable -Name _ompTransientPrompt -Scope Global -ErrorAction Ignore)"
    )
    assert flag_check in code
    assert "$global:_ompTransientPrompt = $false" in code
    assert (
        code.index("} finally {")
        < code.index(flag_check)
        < code.index("$global:_ompTransientPrompt = $false")
    )
    assert "$global:_ompStreaming" not in code
    assert "if (-not $poshHasTransientFlag -and (Get-Module PSReadLine))" in code
    assert "Get-PSReadLineKeyHandler -Bound" in code
    assert "-and $poshHandler.Function -eq 'OhMyPoshEnterKeyHandler'" in code
    assert "Set-PSReadLineKeyHandler -Chord Enter -Function AcceptLine" in code
    assert "-and $poshHandler.Function -eq 'OhMyPoshCtrlCKeyHandler'" in code
    assert "Set-PSReadLineKeyHandler -Chord Ctrl+c -Function CopyOrCancelLine" in code
    # PSReadLine 2.0 (Windows PowerShell 5.1) 互換のため Get-PSReadLineKeyHandler に -Key / -Chord を渡さない
    assert "Get-PSReadLineKeyHandler -Key" not in code
    assert "Get-PSReadLineKeyHandler -Chord" not in code
    assert code.index("Set-PSReadLineOption -EditMode Emacs") < code.index("init pwsh --config")


PROFILE_REDEPLOY_SCRIPT = (
    ROOT / "home/.chezmoiscripts/300_windows/run_after_345_powershell_profile.ps1.tmpl"
)


def test_profile_loader_is_redeployed_when_documents_is_redirected():
    script = PROFILE_REDEPLOY_SCRIPT.read_text(encoding="utf-8-sig")

    assert "[Environment]::GetFolderPath('MyDocuments')" in script
    assert "'PowerShell', 'WindowsPowerShell'" in script
    # Documents 配下のローダーと同じ本文を書く
    assert PROFILE_LOADER_INCLUDE in script
    # ローダー本体と同じ内容を書くため、$HOME ではなく chezmoi のホームを使う
    assert """$managedDocuments = Join-Path '{{ .chezmoi.homeDir | replace "'" "''" }}' 'Documents'""" in script
    # Set-Content -Encoding utf8 は 5.1 が BOM 付き、7 が BOM 無しを書く。
    # chezmoi は .ps1 を pwsh 7 で実行するため、BOM を明示的に付ける必要がある。
    assert "-Encoding utf8" not in strip_comments(script)
    assert "[System.Text.UTF8Encoding]::new($true)" in script
    assert "$bytes[0] -ne 0xEF" in script


def test_profile_loader_renders_an_apostrophe_in_chezmoi_home_dir(tmp_path):
    chezmoi = shutil.which("chezmoi")
    if chezmoi is None:
        pytest.skip("chezmoi が見つからない環境")
    script = PROFILE_REDEPLOY_SCRIPT.read_text(encoding="utf-8-sig")
    context = {"chezmoi": {"homeDir": "C:/Users/O'Brien"}}
    template = "{{ with " + json.dumps(json.dumps(context)) + " | fromJson }}\n" + script + "{{ end }}"
    result = subprocess.run(
        [chezmoi, "--config", str(tmp_path / "chezmoi.toml"), "--source", str(ROOT), "execute-template"],
        input=template,
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    assert "$managedDocuments = Join-Path 'C:/Users/O''Brien' 'Documents'" in result.stdout.splitlines()


def test_shared_git_config_sanitizer_uses_dotnet_apis_only():
    """Env: プロバイダーは Management の読み込みを伴い 0.25 秒かかるため。

    「未設定」と「空文字」の区別を含めた実挙動は
    test_powershell_interactive.py::test_git_config_environment_is_sanitized
    が、配備済みプロファイルを実際に起動して 5.1 / 7 の両方で検証する。
    """
    template = (ROOT / "home/.chezmoitemplates/powershell/git-config-env.ps1").read_text(
        encoding="utf-8-sig"
    )

    assert "Env:GIT_CONFIG" not in template
    assert "Get-ChildItem Env:" not in strip_comments(template)
    assert "$gitConfigKey -eq 'core.fsmonitor'" in template
    assert "$gitConfigValue -eq ''" in template
    assert "[Environment]::SetEnvironmentVariable(\"GIT_CONFIG_VALUE_$i\", 'false')" in template
    assert "'^GIT_CONFIG_(COUNT|KEY_\\d+|VALUE_\\d+)$'" in template


def test_windows_terminal_settings_are_managed_only_by_the_modify_script():
    """341 (json.load で読み直して書く) は廃止した。コメント入りの settings.json で失敗し、既定設定を消すため。"""
    assert not (ROOT / "home/.chezmoiscripts/300_windows/run_after_341_terminal.py.tmpl").exists()
    assert not (ROOT / "config/windows/terminal.json").exists()


def test_standalone_windows_installers_use_supported_winget_detection():
    develop = (ROOT / "scripts/windows/develop.ps1").read_text(encoding="utf-8-sig")
    cuda = (ROOT / "scripts/windows/cuda.ps1").read_text(encoding="utf-8-sig")

    assert "--output json" not in develop
    assert "--output json" not in cuda
    assert "Nvidia.GeForceNow" not in develop
    assert "Nvidia.GeForceNow" not in cuda


def test_agent_cli_installer_only_checks_pi():
    script = (
        ROOT
        / "home"
        / ".chezmoiscripts"
        / "300_windows"
        / "310_packages"
        / "run_onchange_after_314_agent_cli.ps1.tmpl"
    ).read_text(encoding="utf-8-sig")

    # pi は未 mise trust フォルダでの shim 即死を避けるため、公式 GitHub Releases の単体バイナリ zip を
    # SHA-256 検証付きで %LOCALAPPDATA%\Programs\pi\current へ導入する (mise / npm 管理は撤去)
    assert "npm install -g --ignore-scripts '@earendil-works/pi-coding-agent'" not in script
    assert "npm uninstall -g '@earendil-works/pi-coding-agent'" in script
    assert "pi.dev/install.ps1" not in script
    assert "https://github.com/earendil-works/pi/releases/download/v$piVersion/$assetName" in script
    assert "Get-FileHash -LiteralPath $zipPath -Algorithm SHA256" in script
    assert "Set-UserPathEntryBefore -Entry $currentDir -BeforeEntry $miseShimsDir" in script
    assert "uninstall --all 'aqua:earendil-works/pi'" in script
    assert "& $currentExe --version" in script
    # config.toml.tmpl 側から aqua:earendil-works/pi が外れていること
    mise_config = (ROOT / "home" / "dot_config" / "mise" / "config.toml.tmpl").read_text(
        encoding="utf-8"
    )
    assert "aqua:earendil-works/pi" not in mise_config
    # pi 以外の AI CLI (Claude Code・Copilot CLI・OpenCode) は入れない (ADR-0037)
    for retired in ("claude.ai/install", "GitHub.Copilot", "@opencode/cli"):
        assert retired not in script, retired
    # 展開済みバイナリを起動確認してから current へ切替
    assert "Move-Item -LiteralPath $sourcePayloadDir -Destination $currentDir" in script
    # ダウンロード・展開・起動確認・npm 撤去の失敗を握り潰さない
    assert script.count("$LASTEXITCODE -ne 0") >= 3
    assert "$stagedExitCode -ne 0" in script
    # 旧 npm 撤去は mise の node で動かす (PATH 上の古い winget 版 node を避ける)
    assert script.count("  Use-MiseNode") == 1


def test_chocolatey_setup_supports_v1_and_v2_listing():
    script = ADMIN_SCRIPT.read_text(encoding="utf-8-sig")

    assert "winget install" in script and "Chocolatey.Chocolatey" in script
    assert "community.chocolatey.org/install.ps1" not in script

    assert "$chocoVersion.Major -lt 2" in script
    assert "$listArgs += '--local-only'" in script


def test_scoop_setup_skips_installed_apps_and_invalid_git_config():
    script = (
        ROOT
        / "home"
        / ".chezmoiscripts"
        / "300_windows"
        / "310_packages"
        / "run_once_before_311_scoop.ps1.tmpl"
    ).read_text(encoding="utf-8-sig")

    # プロファイルと同じ実装を共有し、片方だけ直る状態を避ける
    assert '{{ includeTemplate "powershell/git-config-env.ps1" }}' in script
    # 入っているアプリは導入し直さない (sinst が apps/<id>/current の有無で見る)
    assert 'Join-Path $scoopRoot "apps\\$id\\current"' in script
    assert "is already installed." in script
    assert "scoop install failed for" in script


# PowerShell の出力は UTF-8 とは限らない (Windows PowerShell 5.1 は OEM コードページ)
ENCODING_EXEMPT = {"test/test_powershell_interactive.py"}


def test_subprocess_text_mode_specifies_encoding():
    """テストの subprocess は text=True なら encoding も明示する。

    省くと英語版 Windows の既定 (cp1252) で chezmoi の日本語出力を読んで失敗し、
    終了コード 0 のまま stdout が None になる。
    """
    missing = []
    for path in sorted((ROOT / "test").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel in ENCODING_EXEMPT:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if name not in {"run", "check_output", "Popen"}:
                continue
            keywords = {kw.arg for kw in node.keywords}
            if keywords & {"text", "universal_newlines"} and "encoding" not in keywords:
                missing.append(f"{rel}:{node.lineno}")
    assert not missing, missing


MACHINE_WINGET_IDS = [
    "Google.Chrome.EXE",
    "Google.JapaneseIME",
    "7zip.7zip",
    "SourceFoundry.HackFonts",
    "Python.Launcher",
    "Apple.iTunes",
    "Google.GoogleDrive",
    "Dropbox.Dropbox",
    "Ditto.Ditto",
    "Tailscale.Tailscale",
    "Valve.Steam",
    "Wacom.WacomTabletDriver",
]


def test_machine_only_winget_packages_are_installed_by_the_admin_step():
    admin = ADMIN_SCRIPT.read_text(encoding="utf-8-sig")
    winget = (
        ROOT / "home/.chezmoiscripts/300_windows/310_packages/run_once_before_310_winget.ps1.tmpl"
    ).read_text(encoding="utf-8-sig")

    for package_id in MACHINE_WINGET_IDS:
        # UAC を出すものは 309 に 1 回だけ。310 に残すと個別に UAC が出る
        assert f"Id = '{package_id}'" in admin, package_id
        assert f"winst {package_id}" not in winget, package_id
    # マニフェストが scope を宣言していない MSI に --scope を付けると 'No applicable installer' になる
    assert "Id = 'Python.Launcher'; Scope = ''" in admin
    # user scope で入る (UAC なし) ものは 310 に残す
    for package_id in ("Git.Git", "Microsoft.PowerToys", "Discord.Discord"):
        assert f"winst {package_id}" in winget, package_id
        assert package_id not in admin, package_id


def test_chrome_is_installed_as_the_exe_package_and_detected_by_file():
    admin = ADMIN_SCRIPT.read_text(encoding="utf-8-sig")
    winget = (
        ROOT / "home/.chezmoiscripts/300_windows/310_packages/run_once_before_310_winget.ps1.tmpl"
    ).read_text(encoding="utf-8-sig")

    # MSI 版の Google.Chrome は winget の配布元から消えていた (2026-11-03、-1978335212 = パッケージなし)。入れ直そうとして毎回失敗する
    assert "Id = 'Google.Chrome';" not in admin and "winst Google.Chrome\n" not in winget
    # EXE 版は winget list で見つからないことがある (自己更新)。Id の一致ではなく、ファイルで検出する
    assert (
        "'Chrome'         = @{ Id = 'Google.Chrome.EXE'; Scope = 'machine'; "
        "File = 'Google\\Chrome\\Application\\chrome.exe' }"
    ) in admin
    assert (
        "if ($entry.ContainsKey('File'))" in admin and "Test-ProgramFilesFile $entry.File" in admin
    )
    # Chrome を 310 で重ねて入れない (UAC は 309 に 1 回だけ)
    assert "Google.Chrome" not in winget


def test_admin_setup_enables_openssh_server_without_opening_public():
    script = ADMIN_SCRIPT.read_text(encoding="utf-8-sig")

    assert "'OpenSSHServer'" in script
    assert "Add-WindowsCapability -Online -Name 'OpenSSH.Server~~~~0.0.1.0'" in script
    assert "Set-Service -Name sshd -StartupType Automatic" in script
    # 既定の規則は Profile=Any (Public を含む) なので Domain / Private に絞る
    assert "-Profile Domain, Private -Enabled True" in script
    assert "-PolicyStore ActiveStore" in script
    # applejxd の機械だけ
    assert "$SshdWanted = $true" in script and "$SshdWanted = $false" in script


def test_admin_setup_points_sshd_at_a_stable_pwsh_path():
    script = ADMIN_SCRIPT.read_text(encoding="utf-8-sig")

    # MSIX の pwsh は更新のたびにパスが変わり、sshd のログインが全部失敗するので、固定パスの MSI を使う
    assert "'PowerShellMsi'" in script
    assert "InstallerType = 'wix'" in script and "Force = $true" in script
    assert "'--installer-type'" in script and "'--force'" in script
    assert "'SshDefaultShell'" in script
    assert "-Name DefaultShell" in script
    # 無いシェルを指さない (ログイン不能になる)
    assert "not found; install PowerShell 7 (MSI) first" in script
    # 一発実行でも既定の -c のまま使う (DefaultShellCommandOption は変えない)
    assert "DefaultShellCommandOption" not in script


def test_power_settings_are_applied_every_run_and_never_sleep_on_ac():
    script = (ROOT / "home/.chezmoiscripts/300_windows/run_after_331_power.ps1").read_text(
        encoding="utf-8-sig"
    )

    # 毎回明示的に当てる (run_once だと後から戻されても直らない)
    assert not (ROOT / "home/.chezmoiscripts/300_windows/run_once_after_331_power.ps1").exists()
    assert "Set-PowerValue SUB_SLEEP STANDBYIDLE -Ac 0 -Dc 600" in script
    assert "Set-PowerValue SUB_SLEEP HIBERNATEIDLE -Ac 0 -Dc 0" in script
    # AC は蓋を閉じても何もしない、バッテリーはスリープ
    assert "Set-PowerValue SUB_BUTTONS LIDACTION -Ac 0 -Dc 1 -Optional" in script
    assert "7bc4a2f9-d8fc-4469-b07b-33eb785aaca0 -Ac 0 -Optional" in script
    assert "powercfg /setactive SCHEME_CURRENT" in script


def test_powershell_path_expands_unexpanded_variables_for_ssh_sessions():
    """sshd 経由のセッションは PATH の %VAR% を展開せず渡す。WindowsApps のエイリアスが引けなくなる。"""
    profile = (ROOT / "home/dot_config/powershell/profile.ps1.tmpl").read_text(encoding="utf-8-sig")

    assert "[System.Environment]::ExpandEnvironmentVariables($_)" in profile


def test_7zip_registers_a_selectable_default_app_instead_of_setting_userchoice():
    script = (
        ROOT / "home/.chezmoiscripts/300_windows/320_regkey/run_once_after_322_7zip.ps1"
    ).read_text(encoding="utf-8-sig")

    # UserChoice は保護されていて書けない。既定アプリの一覧に出る形 (ProgID + Capabilities) で登録する
    assert "UserChoice" not in script.replace("UserChoice is protected", "")
    assert "RegisteredApplications" in script
    assert "OpenWithProgids" in script
    assert "FileAssociations" in script
    assert '7zG.exe" x "%1" -o*' in script
    # 値が揃っていれば何もしない (冪等)
    assert "$pending.Count -eq 0" in script


def test_shell_defaults_set_execution_policy_and_default_terminal_in_hkcu_only():
    script = (
        ROOT / "home/.chezmoiscripts/300_windows/320_regkey/run_once_after_323_shell_defaults.ps1"
    ).read_text(encoding="utf-8-sig")

    assert r"HKLM:\SOFTWARE\Policies" in script  # Group Policy は読むだけ
    assert "Set-ExecutionPolicy" not in script  # モジュールに依存せず HKCU へ直接書く
    assert "'RemoteSigned', 'Unrestricted', 'Bypass'" in script  # 緩い設定は下げない
    assert "{2EACA947-7F5F-4CFA-BA87-8F7FBEEFBE69}" in script
    assert "{E12CFF52-A866-4C77-9A90-F570A7AA2C6B}" in script
    # HKLM への書き込みは無い
    assert "New-ItemProperty -LiteralPath $Key" in script
    assert "Set-RegistryString HKLM" not in script


def test_suggestions_are_turned_off_every_apply():
    hkcu = (
        ROOT / "home/.chezmoiscripts/300_windows/320_regkey/run_after_324_suggestions.ps1"
    ).read_text(encoding="utf-8-sig")

    # 更新で戻されるので毎回当てる。値が 0 なら何もしない。書けない値は警告して続ける
    assert "SubscribedContent-338389Enabled" in hkcu and "SystemPaneSuggestionsEnabled" in hkcu
    assert "Start_IrisRecommendations" in hkcu and "ShowSyncProviderNotifications" in hkcu
    assert "if ($current -eq 0) { continue }" in hkcu
    assert "Windows refused to write" in hkcu
    # ウィジェットは HKCU (TaskbarDa) も HKLM のポリシーも書けなかったので、自動化しない
    assert "TaskbarDa" not in hkcu.replace("(weather)", "")
    assert "AllowNewsAndInterests" not in ADMIN_SCRIPT.read_text(encoding="utf-8-sig")


def test_admin_setup_enables_the_builtin_sudo_safely_for_the_personal_machine_only():
    script = ADMIN_SCRIPT.read_text(encoding="utf-8-sig")

    assert "'Sudo'" in script
    # applejxd のときだけ ($SudoWanted は applejxd のブロックで $true)
    assert (
        script.index("$SudoWanted = $true")
        < script.index("{{- else }}")
        < script.index("$SudoWanted = $false")
    )
    # 公式の手順で、既定の forceNewWindow (sudo のたびに UAC。normal / disableInput は選ばない)
    assert "config --enable forceNewWindow" in script
    assert "--enable normal" not in script and "--enable disableInput" not in script
    # 24H2 より前 (sudo.exe が無い) とポリシーで無効に固定された機械は飛ばす。有効な方式は選び直さない
    assert "Test-SudoSupported" in script and "Test-SudoAllowedByPolicy" in script
    assert "[int]$value -ge 1" in script
    assert r"Microsoft\Windows\CurrentVersion\Sudo" in script


def test_power_settings_are_read_back_and_a_mismatch_only_warns():
    script = (ROOT / "home/.chezmoiscripts/300_windows/run_after_331_power.ps1").read_text(
        encoding="utf-8-sig"
    )

    # 設定した値を powercfg /q で読み取って確かめる (表示の言語に依らず、末尾の 2 つの 0x… を AC・DC とする)
    assert "function Get-PowerValue" in script and "0x[0-9A-Fa-f]{8}" in script
    assert "$script:Expected" in script
    # 上書きされていても apply は止めない (警告だけ)。設定が無い機種の任意の項目は確かめない
    assert "Write-Warning ('Power settings differ" in script
    assert "if (-not $e.Optional)" in script
    assert script.rindex("Write-Warning ('Power settings differ") > script.rindex(
        "powercfg /setactive"
    )


HOST_LIMITED = {
    "StreamDeck": "Elgato.StreamDeck",
    "Wacom": "Wacom.WacomTabletDriver",
    "Steam": "Valve.Steam",
    "iTunes": "Apple.iTunes",
}


def test_device_and_usage_specific_packages_are_limited_to_the_named_host():
    admin = ADMIN_SCRIPT.read_text(encoding="utf-8-sig")
    winget = (
        ROOT / "home/.chezmoiscripts/300_windows/310_packages/run_once_before_310_winget.ps1.tmpl"
    ).read_text(encoding="utf-8-sig")
    allowed = admin.index("$AllowedTargets")
    host_gate = admin.rindex("{{- if eq (lower .chezmoi.hostname)", 0, allowed)
    # applejxd の条件の内側で、さらに hostname で絞る。ゲートの終わりまでに入れ子が閉じる
    assert admin.rindex("regexMatch", 0, host_gate) < host_gate
    block_end = admin.index("{{- end }}", host_gate)
    block = admin[host_gate:block_end]

    for key, package_id in HOST_LIMITED.items():
        assert f"'{key}'" in block and f"Id = '{package_id}'; Scope = 'machine'" in block, key
        assert admin.count(f"Id = '{package_id}'") == 1, key  # ほかの場所に重ねて書かない
        assert package_id not in winget, key


def test_gpu_power_dir_is_recreated_without_following_links():
    """SYSTEM のタスクが実行するスクリプトの置き場。リンクならリンクだけ外す。"""
    admin = ADMIN_SCRIPT.read_text(encoding="utf-8-sig")
    start = admin.index("function Enable-GpuPowerLimit")
    body = admin[start : admin.index("Register-ScheduledTask", start)]

    assert "ReparsePoint" in body
    assert "[IO.Directory]::Delete($GpuPowerDir)" in body
    assert "Remove-Item -LiteralPath $GpuPowerDir -Recurse -Force" in body
    # リンクの判定は再帰削除より先
    assert body.index("ReparsePoint") < body.index("-Recurse")


def test_wsl_ssh_goes_through_tailscale_serve_not_firewall_rules():
    """WSL への SSH は `tailscale serve` で通す (規則は要らないと実測済み)。

    mirrored では Tailscale 経由のパケットが VM へ転送されない。手動用のスクリプトは
    どちらも廃止済みで、手順は docs にある。復活させない。
    """
    scripts = ROOT / "scripts" / "windows"
    # sshd.ps1: 309_admin が自動化済み (OpenSSHServer / SshDefaultShell)。手動実行は設定を戻す
    assert not (scripts / "sshd.ps1").exists()
    # netsh.ps1: Public を開ける形で始まり、規則は Tailscale 経由に不要と分かった
    assert not (scripts / "netsh.ps1").exists()
    doc = (ROOT / "docs" / "spec" / "platform-wsl.md").read_text(encoding="utf-8")
    assert "tailscale serve --bg --tcp 50022 tcp://localhost:50022" in doc


def test_authorized_keys_acl_discards_explicit_aces_before_removing_inheritance():
    """/inheritance:r は継承された ACE しか消さない。既存の明示的な ACE は /reset で先に捨てる。"""
    key_script = ROOT / "home/.chezmoiscripts/300_windows/run_after_348_authorized_keys.ps1.tmpl"
    script = key_script.read_text(encoding="utf-8-sig")

    assert "'/reset'" in script
    assert script.index("'/reset'") < script.index("'/inheritance:r'")


def test_elevated_scripts_do_not_trust_environment_variables_for_paths():
    """昇格する 309・348 は、書き込み先・実行ファイルの場所を環境変数に任せない。

    環境変数は通常権限のプロセスが書き換えられる。既知のフォルダ API で決め、昇格した子を PATH・cwd 探索に任せない。
    試験用の ProgramData の差し替え (348) は、昇格していないときだけ効く。
    """
    key_script = ROOT / "home/.chezmoiscripts/300_windows/run_after_348_authorized_keys.ps1.tmpl"
    admin = ADMIN_SCRIPT.read_text(encoding="utf-8-sig")
    key = key_script.read_text(encoding="utf-8-sig")

    for name, script in (("309", admin), ("348", key)):
        for forbidden in ("$env:ProgramData", "$env:ProgramFiles", "$env:ChocolateyInstall"):
            assert forbidden not in script, (name, forbidden)
        assert "FilePath     = Join-Path ([Environment]::GetFolderPath('System'))" in script, name
        assert "FilePath     = 'powershell.exe'" not in script, name
    # SYSTEM のタスクが実行する here-string (nvidia-smi の探索) だけは、実行時の SYSTEM の環境を読む
    assert admin.count("$env:SystemRoot") == 1
    # 昇格している間の choco は、PATH (ユーザーが書き込める場所を含む) ではなく、マシン側の既知の場所だけから探す
    choco = admin[admin.index("function Get-ChocoPath") :]
    choco = choco[: choco.index("\n}\n")]
    assert "if (-not (Test-IsElevated)) {" in choco
    assert choco.index("Get-Command choco") > choco.index("if (-not (Test-IsElevated)) {")
    assert choco.rindex("Get-Command choco") < choco.index("$roots =")
    # 試験用の差し替えは、昇格していないときだけ読む
    assert "$testProgramData = if ($isElevated) { $null } else { $env:CHEZMOI_348_TEST_PROGRAMDATA }" in key
    assert key.count("$env:CHEZMOI_348_TEST_PROGRAMDATA") == 1


def test_wsl_platform_is_installed_without_a_distribution_for_applejxd():
    admin = ADMIN_SCRIPT.read_text(encoding="utf-8-sig")
    winget = (
        ROOT / "home/.chezmoiscripts/300_windows/310_packages/run_once_before_310_winget.ps1.tmpl"
    ).read_text(encoding="utf-8-sig")

    assert (
        "'WslPlatform'" in admin
        and "$WslWanted = $true" in admin
        and "$WslWanted = $false" in admin
    )
    # ディストロは入れない。判定は wsl --version の終了コード。最新へ更新する
    assert "'--install', '--no-distribution'" in admin
    assert "'--version'" in admin or "wsl.exe --version" in admin
    assert "@('--update')" in admin
    # winget の Microsoft.WSL は古い (2.7.13) ので使わない
    assert "Microsoft.WSL" not in admin and "Microsoft.WSL" not in winget
    # 再起動が要ることを出す (VirtualMachinePlatform)
    assert "a restart is needed" in admin


WSL_SANDBOX = ROOT / "scripts/windows/wsl-sandbox"


def test_wsl_sandbox_script_is_manual_and_isolates_the_distro():
    raw = (WSL_SANDBOX / "create.ps1").read_bytes()
    script = raw.decode("utf-8-sig")

    # PowerShell 5.1 が CP932 として読まないよう BOM 付き
    assert raw.startswith(b"\xef\xbb\xbf")
    # 隔離: Windows のドライブと interop を切る。rootfs は公式の current/ から SHA256 検証
    for line in ("[automount]", "enabled=false", "[interop]", "appendWindowsPath=false"):
        assert line in script, line
    assert "releases/24.04/current" in script and "SHA256SUMS" in script
    # 既存ディストロは削除しない (作り直しは手動)
    assert "'--unregister'" not in script and "wsl.exe --unregister" not in script
    # 関数呼び出しの -- は PowerShell が消すので、wsl.exe の引数は配列で渡す
    assert "function Invoke-Wsl([string[]]$WslArgs)" in script
    # chezmoi の自動実行の対象に入れない
    assert not list((ROOT / "home").rglob("*wsl-sandbox*"))


def test_wsl_sandbox_guest_files_are_lf_and_have_all_placeholders_resolved_by_setup():
    guest = WSL_SANDBOX / "guest"
    names = ["setup.sh", "sbx-run.sh", "sbx-help.sh", "sbx-AGENTS.md"]
    for name in names:
        data = (guest / name).read_bytes()
        assert b"\r" not in data, name

    setup = (guest / "setup.sh").read_text(encoding="utf-8")
    placeholders = set()
    for name in names[1:]:
        placeholders |= set(re.findall(r"@([A-Z]+)@", (guest / name).read_text(encoding="utf-8")))
    # setup.sh が置き換えるのは USER / HOST / MEMORY だけ
    assert placeholders <= {"USER", "HOST", "MEMORY"}
    for key in placeholders:
        assert f"@{key}@" in setup, key

    # sbx-run は docker オプションを渡させず、既定でネットワークを切る
    run = (guest / "sbx-run.sh").read_text(encoding="utf-8")
    assert "net=none" in run and "--cap-drop ALL" in run and "no-new-privileges" in run
    assert "-*) echo" in run  # 未対応のオプションを拒否する


def test_wsl_sandbox_masks_timesyncd_so_it_does_not_fight_other_distros_over_the_shared_clock():
    # WSL2 の全ディストロは同じカーネル時計を共有する。timesyncd が複数動くと tick が偏り、
    # 単調時計が約 2% 遅れる (see docs/spec/sandbox/wsl-sandbox.md#時刻同期)
    setup = (WSL_SANDBOX / "guest/setup.sh").read_text(encoding="utf-8")
    assert "systemctl mask --now systemd-timesyncd" in setup

    script = (WSL_SANDBOX / "create.ps1").read_bytes().decode("utf-8-sig")
    assert "is-enabled', 'systemd-timesyncd'" in script
    assert "-eq 'masked'" in script


def test_pwsh_update_check_is_disabled():
    """TEMP-REMOVE: pwsh 7.6.x の更新通知クラッシュの一時対処。上流が直ったら削除する。"""
    path = (
        ROOT
        / "home"
        / ".chezmoiscripts"
        / "300_windows"
        / "run_after_351_pwsh_update_check_off.ps1"
    )
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM が必要"
    script = raw.decode("utf-8-sig")
    assert "POWERSHELL_UPDATECHECK" in script
    assert "'Off', 'User'" in script


WINDOWS_SCRIPTS = ROOT / "home" / ".chezmoiscripts" / "300_windows"
ENV_PATH_TEMPLATE = ROOT / "home" / ".chezmoitemplates" / "powershell" / "env-path.ps1"


def test_env_path_template_writes_user_path_as_expand_string():
    # SetEnvironmentVariable / setx は REG_EXPAND_SZ を REG_SZ に降格させ、PATH 内の %VAR% が展開されなくなる
    # (see docs/spec/cli-management.md#windows-の-path-の扱い)
    source = ENV_PATH_TEMPLATE.read_text(encoding="utf-8")
    code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    assert "DoNotExpandEnvironmentNames" in code
    assert "RegistryValueKind]::ExpandString" in code
    # 既に降格した値は、追記が無くても ExpandString で書き直す
    assert "GetValueKind('Path')" in code
    assert "WM_SETTINGCHANGE" in source
    assert "SetEnvironmentVariable" not in code
    assert not re.search(r"\bsetx\b", code, re.IGNORECASE)
    assert "{{" not in source, "テンプレート構文を書くと自分自身を再帰して取り込む"


def test_windows_scripts_share_the_env_path_helpers():
    include = '{{ includeTemplate "powershell/env-path.ps1" }}'
    users = [
        "310_packages/run_once_before_309_admin.ps1.tmpl",
        "310_packages/run_onchange_after_313_mise.ps1.tmpl",
    ]
    for name in users:
        source = (WINDOWS_SCRIPTS / name).read_text(encoding="utf-8-sig")
        assert include in source, name
        # PATH の読み直しと永続化は共通関数を通す。手書きの複製を残さない
        assert "function Update-PathFromEnvironment" not in source, name
        assert "GetEnvironmentVariable('Path'" not in source, name
        assert "SetEnvironmentVariable('Path'" not in source, name
        assert include_before_first_use(source), name


def include_before_first_use(source: str) -> bool:
    head = source.split('includeTemplate "powershell/env-path.ps1"')[0]
    return "Update-PathFromEnvironment" not in head and "Add-UserPathEntry" not in head


# --- bash / zsh の機能の PowerShell 版 (docs/spec/shell.md#bashzsh-と-powershell-の対応) -------------------------

POWERSHELL_DIR = ROOT / "home/dot_config/powershell"
MODULES_DIR = POWERSHELL_DIR / "modules"
# モジュールの外から呼ばない補助関数 (manifest の FunctionsToExport には載せない)
INTERNAL_MODULE_FUNCTIONS = {
    "ShellShortcuts": {"Show-DirectoryTree"},
    "ShellGit": {"Test-GitRepository"},
    "ShellArchive": {"Get-TarFlavor", "ConvertTo-TarPath", "Get-TarExtractOption"},
    "ShellCpp": {"Test-RuncppSanitizer"},
    "ShellPi": {"Get-PiDryArgument", "Get-PiExecutable"},
    "ShellSnippets": {"Get-SnippetTable", "Resolve-SnippetText"},
}


def module_names() -> list[str]:
    return sorted(path.name for path in MODULES_DIR.iterdir() if path.is_dir())


def test_linux_parity_functions_are_autoloaded_modules_whose_manifests_list_every_function():
    """関数は起動時に dot-source せず、小さなモジュールにして使うときに自動で読み込む。

    ファイルを 1 つ読むごとに起動が約 16 ms 遅くなるため。PowerShell の自動読み込みは、manifest の
    FunctionsToExport を見て、その関数を初めて呼んだときにモジュールを読む。一覧が実体とずれると、
    関数が呼べない (載せ忘れ) か、補助関数が外へ出る (載せすぎ) ので、一致を固定する。
    """
    assert {
        "PersonalShell", "ShellArchive", "ShellCpp", "ShellGit", "ShellPi", "ShellShortcuts", "ShellSnippets",
    } <= set(module_names())
    assert "ShellPk" not in module_names()
    for name in module_names():
        module = MODULES_DIR / name
        manifest = (module / f"{name}.psd1").read_text(encoding="utf-8-sig")
        body = (module / f"{name}.psm1").read_text(encoding="utf-8-sig")
        assert f"RootModule = '{name}.psm1'" in manifest
        exported = set(re.findall(r"'([^']+)'", re.search(r"FunctionsToExport = @\((.*?)\)", manifest, re.S).group(1)))
        # 関数の定義は行頭の `function 名 {` だけ (入れ子の関数・文字列の中は数えない)
        defined = set(re.findall(r"^function ([\w-]+) \{", body, re.M))
        assert exported == defined - INTERNAL_MODULE_FUNCTIONS.get(name, set()), name
        assert INTERNAL_MODULE_FUNCTIONS.get(name, set()) <= defined, name
        # ワイルドカードの一覧は、自動読み込みが関数を見つけられなくなる
        assert "*" not in re.search(r"FunctionsToExport = @\((.*?)\)", manifest, re.S).group(1)


def test_profile_loads_one_interactive_file_and_no_function_files_at_startup():
    profile = (POWERSHELL_DIR / "profile.ps1.tmpl").read_text(encoding="utf-8-sig")
    tail = split_at_interactive_guard(profile)[1]

    # 新しい関数のファイルを増やすと起動が遅くなる。読むのは interactive.ps1 の 1 つだけ
    assert '. "$PSScriptRoot/commands/interactive.ps1"' in tail
    for name in ("shortcuts", "git", "archive", "cpp", "pi", "snippets", "completion", "readline", "environment", "personal"):
        assert f"commands/{name}.ps1" not in profile, name
    interactive = (POWERSHELL_DIR / "commands/interactive.ps1").read_text(encoding="utf-8-sig")
    # PSModulePath に modules/ を足す (自動読み込みの前提)
    assert "'..', 'modules'" in interactive
    assert "$env:PSModulePath" in interactive
    # -EditMode は割り当てを初期化するので、interactive.ps1 はその後に読む
    assert tail.index("-EditMode Emacs") < tail.index("commands/interactive.ps1")
    assert "-EditMode" not in strip_comments(interactive)


def test_interactive_setup_does_not_scan_the_path_at_startup():
    """Get-Command は PATH 全体を走査して 0.1 秒以上かかる。トップレベルでは呼ばない (関数・スクリプトブロックの中は使うときだけ)。"""
    interactive = strip_comments((POWERSHELL_DIR / "commands/interactive.ps1").read_text(encoding="utf-8-sig"))
    top_level = []
    depth = 0
    for line in interactive.splitlines():
        if depth == 0 and not line.startswith("function "):
            top_level.append(line)
        depth += line.count("{") - line.count("}")
    top_level_code = "\n".join(top_level)
    assert "Get-Command" not in top_level_code
    assert "Find-Executable" not in top_level_code
    # Management / Utility モジュールを読み込む cmdlet も、トップレベルでは呼ばない (初回に数十 ms。プロバイダーを直接呼ぶ)
    for cmdlet in ("Test-Path", "Remove-Item", "Get-ChildItem", "Join-Path", "Split-Path", "Get-Item", "Set-Alias", "New-Alias"):
        assert cmdlet not in top_level_code, cmdlet
    # fzf の既定のコマンドは、道具が無ければ標準のコマンドへ落ちる形にする (起動時に有無を調べない)
    assert "||" in interactive


def test_repo_local_temp_is_set_before_the_interactive_guard_without_cmdlets():
    """Linux の .zshenv の _tmpdir_repo_local_update に相当する。非対話 (エージェント) でも効く。"""
    profile = (POWERSHELL_DIR / "profile.ps1.tmpl").read_text(encoding="utf-8-sig")
    head = split_at_interactive_guard(profile)[0]

    assert "function Update-RepoLocalTemp {" in head
    assert head.index("function Update-RepoLocalTemp {") < head.index("\nUpdate-RepoLocalTemp\n")
    # cd のたびの追従 (PowerShell 6 以降。5.1 は起動時だけ)
    assert "$global:RepoLocalTempHook = { Update-RepoLocalTemp }" in head
    assert "LocationChangedAction = $global:RepoLocalTempHook" in head
    # 再読み込みで自分のハンドラを前のハンドラにしない (読み戻すのはデリゲートなので、登録後に控えて比べる)
    assert "$global:RepoLocalTempInstalled" in head and "$global:ChpwdInstalled" in head
    # pi のセッションの置き場と、元の値の控えは Linux 版と同じ名前・形
    assert "_TMPDIR_REPO_LOCAL_ORIG" in head and "_TMPDIR_REPO_LOCAL_ORIG_TMP" in head
    assert "'\\s\\'" in head
    # 書き込みの試しはしない (ファイルの作成はウイルス対策の走査で起動が遅れる)
    function = head[head.index("function Update-RepoLocalTemp {"):head.index("\nUpdate-RepoLocalTemp\n")]
    assert "WriteAllText" not in function
    assert "CreateDirectory" in function
    # ジャンクションと UNC のリポジトリでは、向けない
    assert "ReparsePoint" in function and "StartsWith('\\\\')" in function


def test_snippets_are_generated_from_the_zeno_yaml_for_windows():
    template = (POWERSHELL_DIR / "snippets.json.tmpl").read_text(encoding="utf-8-sig")
    # 先頭の説明 (テンプレートのコメント) は検査の対象にしない
    template = re.sub(r"\{\{-\s*/\*.*?\*/\s*-\}\}", "", template, flags=re.S)

    # Unix のコマンドが中心の ros2・tmux は読まない。00_config.yml は通じるものだけを選ぶ
    for name in ("01_git", "02_docker", "05_gh", "10_cpp"):
        assert f'"{name}"' in template
    assert "03_ros2" not in template and "04_tmux" not in template
    assert '"null," "*> $null"' in template
    for unix_only in ("find,", "grep,", "relogin,"):
        assert unix_only not in template
    # 展開は Space のキー。Enter は oh-my-posh のハンドラがあるので置き換えない
    interactive = (POWERSHELL_DIR / "commands/interactive.ps1").read_text(encoding="utf-8-sig")
    assert "-Chord 'Spacebar'" in interactive
    assert "Expand-Snippet" in interactive
    assert "-Chord 'Enter'" not in interactive


def test_cli_tools_behind_the_powershell_helpers_are_declared_for_windows():
    mise = (ROOT / "home/dot_config/mise/config.toml.tmpl").read_text(encoding="utf-8-sig")
    windows_tools = mise.split("{{- if ne .chezmoi.os \"windows\" }}", 1)[0]
    # cat=bat・ll/lt=eza・fzf の既定のコマンド=rg・y=yazi。Windows の [tools] (ne windows の外) に宣言する
    for tool in ('bat = "latest"', 'eza = "latest"', 'ripgrep = "latest"', 'yazi = "latest"'):
        assert tool in windows_tools, tool
    # yt-dlp は個人 PC だけ (audio-dl / video-dl)
    assert 'yt-dlp = "latest"' in windows_tools
    assert windows_tools.index("applejxd") < windows_tools.index('yt-dlp = "latest"')

    scoop = (ROOT / "home/.chezmoiscripts/300_windows/310_packages/run_once_before_311_scoop.ps1.tmpl").read_text(
        encoding="utf-8-sig"
    )
    # zstd は mise の registry に無いので scoop (zpack / zunpack が使う)
    assert re.search(r"^sinst .*\bzstd\b", scoop, re.M)
    winget = (ROOT / "home/.chezmoiscripts/300_windows/310_packages/run_once_before_310_winget.ps1.tmpl").read_text(
        encoding="utf-8-sig"
    )
    assert "Install-ModuleIfMissing posh-git" in winget


def test_personal_powershell_functions_are_not_deployed_to_other_machines():
    ignore = (ROOT / "home/.chezmoiignore.tmpl").read_text(encoding="utf-8-sig")
    personal = ignore.split('{{- if not (regexMatch "(?i)(^|\\\\\\\\)applejxd$" .chezmoi.username) }}', 1)[1]

    assert ".config/powershell/modules/PersonalShell/**" in personal.split("{{- end }}", 1)[0]
    # 個人用の関数は、プロファイルへの dot-source を持たず、他の機では配られない (自動読み込みなので参照も無い)
    assert "PersonalShell" not in (POWERSHELL_DIR / "profile.ps1.tmpl").read_text(encoding="utf-8-sig")


def test_krun_waits_for_the_child_and_ships_windows_cmd_wrapper():
    """Windows の os.execvp は子の終了を待たず終了コードも失うため subprocess.call を使い、入口は krun.cmd に統一する。"""
    krun = (ROOT / "home/dot_local/bin/executable_krun").read_text(encoding="utf-8")
    krun_cmd = (ROOT / "home/dot_local/bin/krun.cmd").read_bytes()

    assert 'if os.name == "nt":' in krun
    assert "resolve_windows_sh" in krun
    assert "return subprocess.call(" in krun
    assert 'os.execvp("sh"' in krun
    assert b"\r\n" in krun_cmd and b"\n" not in krun_cmd.replace(b"\r\n", b"")
    assert b"PYTHONUTF8=1" in krun_cmd
    assert b"exit /b %errorlevel%" in krun_cmd


@pytest.mark.parametrize(
    ("launcher", "target"),
    [
        ("home/dot_local/bin/krun.cmd", ".local/bin/krun"),
        ("home/dot_local/bin/tachy.cmd", ".agents/skills/ai-pr-pipeline/scripts/tachy_cli.py"),
    ],
)
def test_python_cmd_launchers_fall_back_without_running_windowsapps(launcher, target, tmp_path):
    source = ROOT / launcher
    raw = source.read_bytes()
    assert raw.startswith(b"@echo off\r\n")
    assert b"\n" not in raw.replace(b"\r\n", b"")
    if os.name != "nt":
        return

    sys32 = Path(os.environ["SYSTEMROOT"]) / "System32"
    windows_apps = tmp_path / "WindowsApps"
    windows_apps.mkdir()
    # where.exe は Python の引数で失敗する。起動に失敗する py と Store の別名を再現する。
    shutil.copy2(sys32 / "where.exe", tmp_path / "py.exe")
    shutil.copy2(sys32 / "where.exe", windows_apps / "python.exe")
    shutil.copy2(source, tmp_path / source.name)
    fake_home = tmp_path / "Test Home!"
    script = fake_home / target
    script.parent.mkdir(parents=True)
    script.write_text(
        "import sys\nprint(sys.flags.utf8_mode, sys.argv[1:])\nraise SystemExit(7)\n",
        encoding="utf-8",
    )
    env = dict(os.environ, USERPROFILE=str(fake_home), PATH=f"{tmp_path};{windows_apps};{sys32}")
    args = ["cmd.exe", "/d", "/c", source.name, "hello world!"]

    def run():
        return subprocess.run(
            args, cwd=tmp_path, env=env, capture_output=True, encoding="utf-8", errors="replace"
        )

    missing = run()
    assert missing.returncode == 1 and missing.stdout == ""
    assert f"{source.stem}: Python 3 not found." in missing.stderr

    env["PATH"] += f";{Path(sys.executable).parent}"
    fallback = run()
    assert fallback.returncode == 7, fallback.stderr
    assert fallback.stderr == ""
    assert fallback.stdout.strip() == "1 ['hello world!']"


PI_T3_CMD = ROOT / "home/dot_local/bin/pi-t3.cmd"


def test_pi_t3_cmd_crlf_and_windows_shim_avoidance(tmp_path):
    """pi-t3.cmd は CRLF・単体 pi.exe 優先・mise\\shims 回避・stdout 無汚染を満たす（Windows 実機では実起動も検証）。"""
    raw = PI_T3_CMD.read_bytes()
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")
    text = raw.decode("utf-8")
    assert text.startswith("@echo off\r\n")
    assert r"%LOCALAPPDATA%\Programs\pi\current\pi.exe" in text
    assert "\\mise\\shims\\" in text
    assert "exit /b %errorlevel%" in text
    assert "exit /b 127" in text

    if os.name != "nt":
        return

    sys_root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    sys32 = str(Path(sys_root) / "System32")

    # PATH 上の shims を拾わないこと (ラッパーの pi.exe 探索に当たる実行形式を置く)。
    shim_dir = tmp_path / "Local" / "mise" / "shims"
    shim_dir.mkdir(parents=True)
    shutil.copy2(Path(sys32) / "where.exe", shim_dir / "pi.exe")
    env = dict(os.environ, PATH=f"{shim_dir};{sys32}")
    env.pop("MISE_DATA_DIR", None)

    # 1. 実機に単体バイナリ (%LOCALAPPDATA%\Programs\pi\current\pi.exe) があれば最優先起動・stdout 純粋性を確認する
    real_pi = Path(os.path.expandvars(r"%LOCALAPPDATA%\Programs\pi\current\pi.exe"))
    if real_pi.is_file():
        p_real = subprocess.run(
            ["cmd.exe", "/c", str(PI_T3_CMD), "--version"],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert p_real.returncode == 0, p_real.stderr
        assert p_real.stderr == ""
        assert "SHIM_CALLED" not in p_real.stdout
        assert p_real.stdout.strip() != ""

    # 2. 既定の配置と上書き先を使い分け、文字列順ではなく数値順で最新版を選ぶ。
    default_mise = tmp_path / "Local" / "mise"
    custom_mise = tmp_path / "Custom Mise!"
    for mise_dir, versions in ((default_mise, ("1.9.0", "1.10.0")), (custom_mise, ("1.6.1",))):
        for ver in versions:
            ver_dir = mise_dir / "installs" / "aqua-earendil-works-pi" / ver
            ver_dir.mkdir(parents=True)
            (ver_dir / "pi.cmd").write_bytes(
                f"@echo off\r\nset /p _IN=\r\necho ver={ver} in=[%_IN%] args=[%*]\r\nexit /b 7\r\n".encode("ascii")
            )
    env_mise = dict(env, LOCALAPPDATA=str(tmp_path / "Local"))
    for override, version in (({}, "1.10.0"), ({"MISE_DATA_DIR": str(custom_mise)}, "1.6.1")):
        p_mise = subprocess.run(
            ["cmd.exe", "/c", str(PI_T3_CMD), "--mode", "rpc", "hello world"],
            input="rpc-line\n",
            env=env_mise | override,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert p_mise.returncode == 7, p_mise.stderr
        assert p_mise.stderr == ""
        assert p_mise.stdout.strip() == f'ver={version} in=[rpc-line] args=[--mode rpc "hello world"]'

    # 3. 単体も mise installs も無く PATH に mise\shims しか無い場合は shim を起動せず stderr + exit 127 で終わる
    empty_local = tmp_path / "EmptyLocal"
    empty_local.mkdir()
    env_missing = dict(env, LOCALAPPDATA=str(empty_local))
    p_missing = subprocess.run(
        ["cmd.exe", "/c", str(PI_T3_CMD), "--mode", "rpc"],
        env=env_missing,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert p_missing.returncode == 127
    assert p_missing.stdout == ""
    assert "pi-t3:" in p_missing.stderr


MISE_SCRIPT_TMPL = (
    ROOT / "home/.chezmoiscripts/300_windows/310_packages/run_onchange_after_313_mise.ps1.tmpl"
)


def _render_313_mise_script(home_dir: str = "C:/Users/tester") -> str:
    """chezmoi テンプレートを展開した 313_mise.ps1 本文を返す（chezmoi 不要で静的・構文検証可能）。"""
    env_path_body = ENV_PATH_TEMPLATE.read_text(encoding="utf-8-sig")
    raw = MISE_SCRIPT_TMPL.read_text(encoding="utf-8-sig")
    rendered = raw.replace(
        '{{ include "dot_config/mise/config.toml.tmpl" | sha256sum }}',
        "0" * 64,
    )
    # chezmoi の .chezmoi.homeDir は Windows でもスラッシュ区切り ("C:/Users/...") を返す
    rendered = rendered.replace(
        "{{ .chezmoi.homeDir | toJson }}",
        json.dumps(home_dir.replace("\\", "/")),
    )
    rendered = rendered.replace('{{ includeTemplate "powershell/env-path.ps1" }}', env_path_body)
    assert "{{" not in rendered and "}}" not in rendered
    return rendered


def test_313_mise_script_is_utf8_bom_and_uses_official_mise_run_installer():
    """313_mise.ps1.tmpl は UTF-8 BOM 付きで、旧 winget 版撤去・公式 mise.run/powershell 導入・self-update を行う。"""
    raw = MISE_SCRIPT_TMPL.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "313_mise.ps1.tmpl は UTF-8 BOM 付きである必要がある"
    script = raw.decode("utf-8-sig")
    assert "winget upgrade --id jdx.mise" not in script
    assert "winget uninstall --id jdx.mise --exact" in script
    assert "https://mise.run/powershell" in script
    assert "mise-shim.exe" in script
    assert "self-update --yes" in script
    assert r"Add-UserPathEntry -Path '%USERPROFILE%\.local\bin'" in script
    assert "DOTFILES_" not in script, "本番スクリプトにテスト用環境変数フックを入れない（dot-source + 引数注入で試験する）"
    # 旧 winget 版の撤去失敗では throw せず Write-Warning で手動撤去手順を案内して後続へ進む
    winget_block = script.split("if (-not (Test-Path -LiteralPath $miseExe", 1)[0]
    assert "Write-Warning" in winget_block
    assert "throw " not in winget_block
    assert "0x{0:X8}" in winget_block
    # profile.ps1 でも Get-CachedInitScript (mise 探索) より前に ~/.local/bin が追加されること
    profile = (ROOT / "home/dot_config/powershell/profile.ps1.tmpl").read_text(encoding="utf-8-sig")
    assert profile.index('Add-EnvPathEntry "$env:USERPROFILE\\.local\\bin"') < profile.index(
        "Get-CachedInitScript -Name 'mise'"
    )
    # 314_agent_cli の Use-MiseNode が先に Update-PathFromEnvironment を呼ぶこと
    agent_cli = (
        ROOT / "home/.chezmoiscripts/300_windows/310_packages/run_onchange_after_314_agent_cli.ps1.tmpl"
    ).read_text(encoding="utf-8-sig")
    use_mise_body = agent_cli.split("function Use-MiseNode {", 1)[1].split("\n}", 1)[0]
    assert use_mise_body.index("Update-PathFromEnvironment") < use_mise_body.index("Get-Command mise")
    # 直後の mise install / mise reshim の失敗は従来通り throw で止める
    mise_block = script.split("& $miseExe -C $HomeDir install", 1)[1]
    assert 'throw "mise install failed' in mise_block
    assert 'throw "mise reshim failed' in mise_block


@pytest.fixture(scope="module")
def powershell_parse_inputs(tmp_path_factory):
    """追跡中の PS スクリプト・モジュール・マニフェストを列挙し、テンプレートは自宅・会社向けに描画する。"""
    work = tmp_path_factory.mktemp("powershell-parse")
    patterns = [f"*{ext}{suffix}" for ext in (".ps1", ".psm1", ".psd1") for suffix in ("", ".tmpl")]
    sources = subprocess.check_output(
        ["git", "ls-files", "-z", "--", *patterns], cwd=ROOT, timeout=15,
    ).decode("utf-8").split("\0")
    chezmoi = shutil.which("chezmoi")
    assert chezmoi, "PowerShell のテンプレート検証には chezmoi が必要"
    targets = {}
    for relative in filter(None, sources):
        source = ROOT / relative
        if source.suffix != ".tmpl":
            targets[relative] = str(source)
            continue
        template = source.read_text(encoding="utf-8-sig")
        rendered = set()
        for profile, username in (("home", "applejxd"), ("work", "test-user")):
            context = {
                "work": profile == "work",
                "chezmoi": {
                    "os": "windows",
                    "hostname": "test-host",
                    "username": username,
                    "homeDir": "C:/Users/Test User",
                    "workingTree": "C:/Users/Test User/dotfiles",
                },
            }
            wrapped = "{{ with " + json.dumps(json.dumps(context)) + " | fromJson }}" + template + "{{ end }}"
            result = subprocess.run(
                [chezmoi, "--config", str(work / "chezmoi.toml"), "--source", str(ROOT), "execute-template"],
                input=wrapped.encode("utf-8"), capture_output=True, check=False, timeout=15,
            )
            label = f"{relative} [{profile}]"
            assert result.returncode == 0, f"{label}: {result.stderr.decode('utf-8', errors='replace')}"
            text = result.stdout.decode("utf-8-sig")
            assert "<no value>" not in text, f"{label}: テンプレートの値が未定義"
            # 配布条件で空になることや、両プロファイルで同じ出力になることは正常。
            if text.strip() and text not in rendered:
                rendered.add(text)
                path = work / profile / Path(relative).with_suffix("")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8-sig")
                targets[label] = str(path)
        assert rendered, f"{relative}: 自宅・会社のどちらにも ParseFile に渡せる本文がない"
    assert any(label.endswith(".ps1") for label in targets)
    assert any(".ps1.tmpl [" in label for label in targets)
    return targets


def test_powershell_sources_can_be_prepared_for_parsefile(powershell_parse_inputs):
    """非 Windows でも、全テンプレートの描画失敗と UTF-8 破損は検出する。"""
    for label, path in powershell_parse_inputs.items():
        try:
            Path(path).read_text(encoding="utf-8-sig")
        except UnicodeDecodeError as error:
            pytest.fail(f"{label}: {error}")


def _assert_powershell_parsefile(exe, manifest):
    # スクリプトを起動せず、Parser の構文エラーだけを集約する。
    harness = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$targets = Get-Content -LiteralPath $env:PARSE_MANIFEST -Encoding UTF8 -Raw | ConvertFrom-Json
$failed = $false
foreach ($target in $targets.PSObject.Properties) {
    $errors = $null
    [System.Management.Automation.Language.Parser]::ParseFile($target.Value, [ref]$null, [ref]$errors) | Out-Null
    foreach ($errorItem in $errors) {
        $failed = $true
        $location = '{0}:{1}:{2}' -f $target.Name, $errorItem.Extent.StartLineNumber, $errorItem.Extent.StartColumnNumber
        Write-Output ('{0}: {1}' -f $location, $errorItem.Message)
    }
}
if ($failed) { exit 1 }
"""
    parse_proc = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-Command", harness],
        env=dict(os.environ, PARSE_MANIFEST=str(manifest)),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=60,
    )
    assert parse_proc.returncode == 0, f"{exe} ParseFile: {parse_proc.stdout}\n{parse_proc.stderr}"


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell 専用試験")
def test_313_mise_powershell_51_and_7_syntax_and_winget_lock_fallback(tmp_path, powershell_parse_inputs):
    """全 PowerShell 資産の構文と、313_mise.ps1 の導入・再実行・失敗時の挙動を検証する。"""
    shells = [(name, shutil.which(name)) for name in ("powershell", "pwsh")]
    available = [(name, exe) for name, exe in shells if exe]
    assert available, "powershell または pwsh が見つかりません"
    manifest = tmp_path / "parse-manifest.json"
    manifest.write_text(json.dumps(powershell_parse_inputs), encoding="utf-8")
    for _, exe in available:
        _assert_powershell_parsefile(exe, manifest)

    csc_candidates = list(Path(os.environ.get("SYSTEMROOT", r"C:\Windows")).glob("Microsoft.NET/Framework*/v4.*/csc.exe"))
    assert csc_candidates, ".NET Framework csc.exe が見つかりません"
    csc_exe = csc_candidates[-1]
    wrapper_cs = tmp_path / "FakeMise.cs"
    wrapper_exe = tmp_path / "FakeMise.exe"
    wrapper_cs.write_text(
        "using System; using System.IO;\n"
        "class Program {\n"
        "  static int Main(string[] args) {\n"
        "    string log = Environment.GetEnvironmentVariable(\"FAKE_MISE_LOG\");\n"
        "    if (!string.IsNullOrEmpty(log)) File.AppendAllText(log, string.Join(\" \", args) + Environment.NewLine);\n"
        "    string code = Environment.GetEnvironmentVariable(\"FAKE_MISE_EXIT\") ?? \"0\";\n"
        "    return int.Parse(code);\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    csc_proc = subprocess.run(
        [str(csc_exe), "/nologo", "/target:exe", f"/out:{wrapper_exe}", str(wrapper_cs)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=30,
    )
    assert csc_proc.returncode == 0, csc_proc.stdout + "\n" + csc_proc.stderr

    for shell, exe in available:
        work = tmp_path / shell
        fake_home = work / "home"
        fake_home.mkdir(parents=True)
        fake_bin = work / "bin"
        fake_bin.mkdir(parents=True)
        mise_log = work / "mise_calls.log"
        installer_ps1 = work / "fake-install.ps1"
        reg_subkey = f"Software\\ChezmoiTest313_{os.getpid()}_{shell}"

        rendered_path = work / "313_mise.ps1"
        fake_home_posix = fake_home.as_posix()
        rendered_path.write_text(_render_313_mise_script(fake_home_posix), encoding="utf-8-sig")

        # 初回導入経路: 偽 winget.cmd は list=0 (旧版あり), uninstall=-1978335150 (0x8A150052 ロック失敗)
        (fake_bin / "winget.cmd").write_text(
            "@echo off\r\n"
            'if "%1"=="list" exit /b 0\r\n'
            "echo remove_all: Access is denied. 1>&2\r\n"
            "exit /b -1978335150\r\n",
            encoding="ascii",
        )
        local_bin = fake_home / ".local" / "bin"
        installer_ps1.write_text(
            "if ($env:MISE_INSTALL_MODIFY_PATH -ne '0') { throw 'MISE_INSTALL_MODIFY_PATH must be 0' }\n"
            "$dir = Split-Path -Parent $env:MISE_INSTALL_PATH\n"
            "New-Item -ItemType Directory -Path $dir -Force | Out-Null\n"
            f"Copy-Item -LiteralPath '{wrapper_exe}' -Destination $env:MISE_INSTALL_PATH -Force\n"
            "Set-Content -LiteralPath (Join-Path $dir 'mise-shim.exe') -Value 'shim' -Encoding Ascii\n",
            encoding="utf-8-sig",
        )

        run_cmd = (
            "$k = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey($env:TEST_REG_SUBKEY); "
            "try { "
            "  . $env:TARGET_SCRIPT; "
            "  Invoke-MiseSetup -HomeDir $env:TEST_HOME_POSIX "
            "    -FetchInstaller { Get-Content -LiteralPath $env:TEST_INSTALLER -Raw -Encoding UTF8 } "
            "    -UserPathSubKey $env:TEST_REG_SUBKEY -NoBroadcast; "
            "  $rawPath = [string]$k.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames); "
            "  Write-Output \"REG_PATH=$rawPath\" "
            "} finally { "
            "  $k.Dispose() "
            "}"
        )
        cleanup_cmd = "[Microsoft.Win32.Registry]::CurrentUser.DeleteSubKeyTree($env:TEST_REG_SUBKEY, $false)"

        env = dict(os.environ)
        env["PATH"] = f"{fake_bin};{env.get('PATH', '')}"
        env["USERPROFILE"] = str(fake_home)
        env["TARGET_SCRIPT"] = str(rendered_path)
        env["TEST_HOME_POSIX"] = fake_home_posix
        env["TEST_INSTALLER"] = str(installer_ps1)
        env["TEST_REG_SUBKEY"] = reg_subkey
        env["FAKE_MISE_LOG"] = str(mise_log)
        env["FAKE_MISE_EXIT"] = "0"
        try:
            proc = subprocess.run(
                [exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", run_cmd],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=60,
            )
            combined = proc.stdout + "\n" + proc.stderr
            normalized = re.sub(r"\s+", " ", combined)
            assert proc.returncode == 0, f"{shell} failed unexpectedly: {combined}"
            assert "0x8A150052" in normalized, combined
            assert "winget uninstall --id jdx.mise --exact" in normalized, combined
            assert r"REG_PATH=%USERPROFILE%\.local\bin" in combined, combined
            assert (local_bin / "mise.exe").is_file()
            assert (local_bin / "mise-shim.exe").is_file()
            calls = [line.strip() for line in mise_log.read_text(encoding="utf-8").splitlines() if line.strip()]
            assert any(c.endswith("install") and fake_home_posix in c for c in calls), calls
            assert any(c == "reshim --force" for c in calls), calls
            assert not any(c.startswith("self-update") for c in calls), calls

            # 3. 2 回目実行経路 + 既に展開済みパスが登録されているケースでも重複追記されないことを検証
            mise_log.unlink()
            (fake_bin / "winget.cmd").write_text("@echo off\r\nexit /b 1\r\n", encoding="ascii")
            preset_expanded = (
                "$k = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($env:TEST_REG_SUBKEY, $true); "
                f"$k.SetValue('Path', '{local_bin};C:\\Tools', [Microsoft.Win32.RegistryValueKind]::ExpandString); "
                "$k.Dispose(); " + run_cmd
            )
            proc_second = subprocess.run(
                [exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", preset_expanded],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=60,
            )
            out_second = proc_second.stdout + "\n" + proc_second.stderr
            assert proc_second.returncode == 0, out_second
            # 展開済み C:\...\home\.local\bin が既にあるため %USERPROFILE%\.local\bin を二重追記しない
            assert f"REG_PATH={local_bin};C:\\Tools" in out_second, out_second
            calls_second = [line.strip() for line in mise_log.read_text(encoding="utf-8").splitlines() if line.strip()]
            assert calls_second[0] == "self-update --yes", calls_second
            assert any(c.endswith("install") and fake_home_posix in c for c in calls_second), calls_second
            assert any(c == "reshim --force" for c in calls_second), calls_second

            # 4. 直後の mise install が失敗した場合は従来通り非 0 で確実に失敗すること (self-update 非 0 は警告通過)
            env["FAKE_MISE_EXIT"] = "42"
            proc_fail = subprocess.run(
                [exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", run_cmd],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=60,
            )
            assert proc_fail.returncode != 0
            fail_out = proc_fail.stdout + "\n" + proc_fail.stderr
            assert "self-update --yes failed with exit code 42" in fail_out
            assert "mise install failed with exit code 42" in fail_out
        finally:
            subprocess.run(
                [exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cleanup_cmd],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=15,
            )


def test_pi_self_update_script_and_314_non_downgrade(tmp_path):
    """Windows 用 pi-self-update.ps1 の BOM・SHA256SUMS 検証・実行中 exe 差し替えと 314 非ダウングレードを検証する。"""
    import hashlib
    import http.server
    import threading
    import zipfile

    self_update = ROOT / "home" / "dot_local" / "bin" / "pi-self-update.ps1"
    raw = self_update.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "pi-self-update.ps1 は UTF-8 BOM 付きである必要がある"
    text = raw.decode("utf-8-sig")
    assert "Resolve-PiNormalizedVersion" in text
    assert "Resolve-PiExpectedSha256" in text
    assert "SHA256SUMS" in text
    assert "pi.exe.old." in text

    script_314 = (
        ROOT / "home" / ".chezmoiscripts" / "300_windows" / "310_packages" / "run_onchange_after_314_agent_cli.ps1.tmpl"
    ).read_text(encoding="utf-8-sig")
    assert "Test-PiVersionAtLeast" in script_314
    assert "$piVersion = '1.10.0'" in script_314

    if sys.platform != "win32":
        return

    ps_exe = shutil.which("powershell.exe") or shutil.which("powershell")
    assert ps_exe, "Windows PowerShell 5.1 が見つかりません"

    # 1. PS 5.1 / pwsh 7 両方で構文検証する
    for shell_name in ("powershell.exe", "pwsh.exe"):
        exe = shutil.which(shell_name)
        if not exe:
            continue
        parse_cmd = (
            f"$errors = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
            f"'{self_update}', [ref]$null, [ref]$errors); "
            f"if ($errors.Count -gt 0) {{ $errors | ForEach-Object {{ Write-Error $_.Message }}; exit 1 }}"
        )
        res = subprocess.run(
            [exe, "-NoProfile", "-Command", parse_cmd],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        assert res.returncode == 0, f"{shell_name} syntax error: {res.stderr}"

    # 2. 最小のダミー pi.exe (v1.8.0 と v1.10.0) を生成し、ロック中 exe の無停止差し替え・改ざん拒否・不正バージョン拒否を実測
    def build_dummy_exe(out_exe: Path, ver: str) -> None:
        cs = (
            "using System; using System.Threading;\n"
            "public static class P { public static int Main(string[] args) {\n"
            '  if (args.Length > 0 && args[0] == "--sleep") { Thread.Sleep(10000); return 0; }\n'
            f'  Console.WriteLine("{ver}"); return 0;\n'
            "} }\n"
        )
        cs_path = out_exe.with_suffix(".cs")
        cs_path.write_text(cs, encoding="utf-8")
        cmd = (
            f"$src = Get-Content -LiteralPath '{cs_path}' -Raw; "
            f"Add-Type -TypeDefinition $src -OutputAssembly '{out_exe}' -OutputType ConsoleApplication"
        )
        r = subprocess.run(
            [ps_exe, "-NoProfile", "-Command", cmd],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        assert r.returncode == 0, r.stderr

    install_root = tmp_path / "install_root"
    current_dir = install_root / "current"
    current_dir.mkdir(parents=True)
    old_exe = current_dir / "pi.exe"
    build_dummy_exe(old_exe, "1.8.0")
    (current_dir / ".pi-version").write_text("1.8.0\n", encoding="ascii")

    new_stage = tmp_path / "new_pkg"
    new_stage.mkdir()
    new_exe = new_stage / "pi.exe"
    build_dummy_exe(new_exe, "1.10.0")

    serve_dir = tmp_path / "serve" / "v1.10.0"
    serve_dir.mkdir(parents=True)
    zip_path = serve_dir / "pi-windows-x64.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(new_exe, arcname="pi/pi.exe")
    good_sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    sums_path = serve_dir / "SHA256SUMS"
    sums_path.write_text(f"{good_sha}  pi-windows-x64.zip\n", encoding="ascii")

    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(tmp_path / "serve"), **kwargs)

        def log_message(self, _fmt, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    locker = subprocess.Popen([str(old_exe), "--sleep"])
    try:
        base_url = f"http://127.0.0.1:{port}"
        # 2a. 不正バージョン文字列を拒否する
        bad_ver = subprocess.run(
            [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(self_update),
             "-TargetVersion", "../evil", "-InstallRoot", str(install_root), "-DownloadBaseUrl", base_url, "-Arch", "x64"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        assert bad_ver.returncode != 0
        assert "Invalid Pi target version" in (bad_ver.stdout + bad_ver.stderr)

        # 2b. SHA256SUMS 不一致を拒否し、本番 current/pi.exe (1.8.0) を無傷で保つ
        sums_path.write_text(f"{'0' * 64}  pi-windows-x64.zip\n", encoding="ascii")
        bad_hash = subprocess.run(
            [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(self_update),
             "-TargetVersion", "1.10.0", "-InstallRoot", str(install_root), "-DownloadBaseUrl", base_url, "-Arch", "x64"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        assert bad_hash.returncode != 0
        assert "SHA-256 mismatch" in (bad_hash.stdout + bad_hash.stderr)
        assert (current_dir / ".pi-version").read_text(encoding="ascii").strip() == "1.8.0"

        # 2c. 正常 SHA256SUMS で、旧 pi.exe が起動ロック中でも無停止で 1.10.0 へ差し替わる
        sums_path.write_text(f"{good_sha}  pi-windows-x64.zip\n", encoding="ascii")
        ok_run = subprocess.run(
            [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(self_update),
             "-TargetVersion", "1.10.0", "-InstallRoot", str(install_root), "-DownloadBaseUrl", base_url, "-Arch", "x64"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        assert ok_run.returncode == 0, ok_run.stdout + ok_run.stderr
        assert (current_dir / ".pi-version").read_text(encoding="ascii").strip() == "1.10.0"
        ver_check = subprocess.run(
            [str(old_exe), "--version"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
        assert ver_check.returncode == 0 and ver_check.stdout.strip() == "1.10.0"

        # 3. 314_agent_cli の Test-PiVersionAtLeast が 1.11.0 >= 1.10.0 を True、1.8.0 / 1.10.0-rc.1 >= 1.10.0 を False にする
        fn_start = script_314.index("function Test-PiVersionAtLeast")
        fn_end = script_314.index("\n}", fn_start) + 2
        fn_body = script_314[fn_start:fn_end]
        ver_test = subprocess.run(
            [ps_exe, "-NoProfile", "-Command",
             fn_body + "\n"
             "if (-not (Test-PiVersionAtLeast -Installed '1.11.0' -Minimum '1.10.0')) { exit 11 }\n"
             "if (-not (Test-PiVersionAtLeast -Installed '1.10.0' -Minimum '1.10.0')) { exit 12 }\n"
             "if (Test-PiVersionAtLeast -Installed '1.8.0' -Minimum '1.10.0') { exit 13 }\n"
             "if (Test-PiVersionAtLeast -Installed '' -Minimum '1.10.0') { exit 14 }\n"
             "if (Test-PiVersionAtLeast -Installed '1.10.0-rc.1' -Minimum '1.10.0') { exit 15 }\n"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
        )
        assert ver_test.returncode == 0, ver_test.stdout + ver_test.stderr
    finally:
        locker.terminate()
        with contextlib.suppress(Exception):
            locker.wait(timeout=5)
        server.shutdown()
        thread.join(timeout=5)
