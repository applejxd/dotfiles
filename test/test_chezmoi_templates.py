"""`.chezmoiignore.tmpl` / `.chezmoi.toml.tmpl` / `.chezmoiexternal.toml.tmpl` の
描画結果を検証する。

いずれも chezmoi が apply の最初に読むファイルで、壊れると apply 全体が
止まる。環境差 (Bitwarden のセッション、system Python のバージョン、
既に clone 済みのプラグイン) で分岐する箇所を、ここで条件ごとに固定する。
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
IGNORE_TEMPLATE = ROOT / "home" / ".chezmoiignore.tmpl"
CONFIG_TEMPLATE = ROOT / "home" / ".chezmoi.toml.tmpl"
EXTERNAL_TEMPLATE = ROOT / "home" / ".chezmoiexternal.toml.tmpl"
BITWARDEN_TARGETS = (
    ".config/git/user",
    ".config/sops/age/keys.txt",
    ".config/dotfiles-ai/app.json",
    ".config/dotfiles-ai/app.pem",
    ".config/ai-pr/profiles.json",
    ".config/ai-pr/gitea-bot.token",
)
AI_PR_TOKEN_TEMPLATE = ROOT / "home" / "dot_config" / "ai-pr" / "private_gitea-bot.token.tmpl"
AI_PR_PROFILES_TEMPLATE = ROOT / "home" / "dot_config" / "ai-pr" / "private_profiles.json.tmpl"


def chezmoi_bin() -> str:
    chezmoi = shutil.which("chezmoi")
    if chezmoi is None:
        pytest.skip("chezmoi is not installed")
    return chezmoi


def execute_with_context(template_path: Path, context: dict, env: dict[str, str]) -> str:
    """``.chezmoi`` を ``context`` に差し替えてテンプレートを描画する。"""
    template = (
        "{{ with "
        + json.dumps(json.dumps(context))
        + " | fromJson }}\n"
        + template_path.read_text(encoding="utf-8")
        + "\n{{ end }}"
    )
    result = subprocess.run(
        [chezmoi_bin(), "--source", str(ROOT), "execute-template"],
        input=template,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def render(
    *,
    home: str,
    username: str = "applejxd",
    bw_session: str = "",
    os_name: str = "linux",
    osrelease: str = "Linux",
    data: dict | None = None,
) -> set[str]:
    context = {
        "chezmoi": {
            "os": os_name,
            "username": username,
            "homeDir": home,
            "kernel": {"osrelease": osrelease},
        },
        **(data or {}),
    }
    env = dict(os.environ)
    if bw_session:
        env["BW_SESSION"] = bw_session
    else:
        env.pop("BW_SESSION", None)
    rendered = execute_with_context(IGNORE_TEMPLATE, context, env)
    return {line.strip() for line in rendered.splitlines()}


@pytest.mark.parametrize("target", BITWARDEN_TARGETS)
def test_bitwarden_targets_are_skipped_without_session(tmp_path, target):
    """未ログインの環境で apply が止まらないよう、セッションが無ければ無視する。"""
    assert target in render(home=str(tmp_path))


@pytest.mark.parametrize("target", BITWARDEN_TARGETS)
def test_bitwarden_targets_expand_with_session(tmp_path, target):
    """セッションがあり未展開なら、無視せず展開対象にする。"""
    assert target not in render(home=str(tmp_path), bw_session="dummy-session")


@pytest.mark.parametrize("target", BITWARDEN_TARGETS)
def test_bitwarden_targets_are_expanded_only_once(tmp_path, target):
    """展開済みなら、セッションがあっても引き直さない (diff のたびの解錠を防ぐ)。"""
    path = tmp_path / target
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")
    assert target in render(home=str(tmp_path), bw_session="dummy-session")


@pytest.mark.parametrize("target", (".config/git/user", ".config/sops/age/keys.txt"))
def test_bitwarden_targets_are_personal_only(tmp_path, target):
    """個人 PC 以外では Bitwarden 由来のファイルを置かない。"""
    assert target in render(home=str(tmp_path), username="other", bw_session="dummy")


def test_dotfiles_ai_is_personal_only(tmp_path):
    """個人 PC 以外では ~/.config/dotfiles-ai/ ごと除外する。"""
    rendered = render(home=str(tmp_path), username="other", bw_session="dummy")
    assert ".config/dotfiles-ai/" in rendered
    assert ".config/dotfiles-ai/**" in rendered


def test_tachy_wrapper_is_split_by_os(tmp_path):
    """Windows は tachy (Git Bash) と tachy.cmd (pwsh/cmd) の両方を配り、Unix は tachy のみ配る。"""
    win = render(home=str(tmp_path), os_name="windows")
    assert ".local/bin/tachy" not in win
    assert ".local/bin/tachy.cmd" not in win

    for unix_os in ("linux", "darwin"):
        ux = render(home=str(tmp_path), os_name=unix_os)
        assert ".local/bin/tachy.cmd" in ux
        assert ".local/bin/tachy" not in ux


def test_krun_wrapper_is_split_by_os(tmp_path):
    """Windows は krun (Git Bash) と krun.cmd (pwsh/cmd) の両方を配り、Unix は krun のみ配る。"""
    win = render(home=str(tmp_path), os_name="windows")
    assert ".local/bin/krun" not in win
    assert ".local/bin/krun.cmd" not in win

    for unix_os in ("linux", "darwin"):
        ux = render(home=str(tmp_path), os_name=unix_os)
        assert ".local/bin/krun.cmd" in ux
        assert ".local/bin/krun" not in ux


def test_dotfiles_ai_is_deployed_once_on_windows(tmp_path):
    """Windows でも .config/dotfiles-ai/ はディレクトリだけ戻し、初回のみ展開する。"""
    rendered = render(home=str(tmp_path), os_name="windows", bw_session="session")
    assert "!.config/dotfiles-ai/" in rendered
    assert "!.config/dotfiles-ai/**" not in rendered
    assert ".config/dotfiles-ai/app.json" not in rendered
    assert ".config/dotfiles-ai/app.pem" not in rendered

    # BW_SESSION が無い間は除外される
    no_sess = render(home=str(tmp_path), os_name="windows")
    assert ".config/dotfiles-ai/app.json" in no_sess
    assert ".config/dotfiles-ai/app.pem" in no_sess

    # 展開済みならセッションがあっても再描画しない
    d = tmp_path / ".config" / "dotfiles-ai"
    d.mkdir(parents=True)
    (d / "app.json").write_text("{}", encoding="utf-8")
    (d / "app.pem").write_text("pem", encoding="utf-8")
    after = render(home=str(tmp_path), os_name="windows", bw_session="session")
    assert ".config/dotfiles-ai/app.json" in after
    assert ".config/dotfiles-ai/app.pem" in after














def test_git_user_and_ignore_are_deployed_on_windows(tmp_path):
    """★~/.config/git/config が読む ~/.config/git/ と共通 hooks を Windows でも配る。

    Windows は .config/* を丸ごと除外しているので、戻さないと user.name / email・
    global ignore・共通 hooks ディスパッチャが無いままになる (b414b54 で [user] を分けたときの退行)。
    """
    rendered = render(home=str(tmp_path), os_name="windows", bw_session="session")
    assert "!.config/git/" in rendered
    assert "!.config/git/hooks/" in rendered
    assert "!.config/git/hooks/**" in rendered
    # /** で .config/git 全体を戻すと Bitwarden 由来の user を毎回描画してしまう
    assert "!.config/git/**" not in rendered


@pytest.mark.parametrize("os_name", ["linux", "windows", "darwin"])
def test_git_flow_worktrees_are_made_under_the_repository_tmp(tmp_path, os_name):
    """git-flow-next の worktree の既定 (../<repo>-worktrees/) は作業ツリーの外に出るので、.tmp/worktrees/ に直す。

    テンプレートの ``{{ branch }}`` は git-flow-next の変数 (接頭辞つきのブランチ名。feature/x と hotfix/x が衝突しない) で、
    chezmoi に展開されずに、そのまま残ること。
    """
    context = {"chezmoi": {"os": os_name, "destDir": str(tmp_path), "username": "u"}}
    rendered = execute_with_context(ROOT / "home" / "dot_config" / "git" / "config.tmpl", context, dict(os.environ))
    assert "[gitflow]\n\tworktreePath = .tmp/worktrees/{{ branch }}\n" in rendered


@pytest.mark.parametrize(
    ("username", "data", "personal"),
    [("applejxd", {}, True), ("applejxd", {"work": True}, False), ("worker", {}, False)],
)
def test_git_config_has_a_pushguard_default_only_on_personal_machines(tmp_path, username, data, personal):
    """push 先ガードの既定の許可リスト（自分の GitHub）は、個人の機だけ。会社の機は config.local に足すまで空（ADR-0047 §2）。"""
    context = {"chezmoi": {"os": "linux", "destDir": str(tmp_path), "username": username}, **data}
    rendered = execute_with_context(ROOT / "home" / "dot_config" / "git" / "config.tmpl", context, dict(os.environ))
    has_section = "\n[pushguard]\n\tallow = github.com/applejxd/\n" in rendered
    assert has_section is personal
    assert "\n[pushguard]\n" not in rendered or personal  # 会社の機は、組織名などの具体を一切持たない
    assert ".config/git/config.local" in rendered  # 機ごとの許可リストを足す config.local の include が残る


@pytest.mark.parametrize(
    ("username", "data", "allows"),
    [
        # 会社の機: 答えが無ければ何も出さず（全拒否）、答えは [pushguard] allow へ展開する
        ("worker", {}, []),
        ("worker", {"pushguard_allow": "Acme"}, ["github.com/acme/"]),
        (
            "worker",
            {"pushguard_allow": "acme, ghe.example.com/team/ other"},
            ["github.com/acme/", "ghe.example.com/team/", "github.com/other/"],
        ),
        # 形の違うもの・host 全体・型違いは捨てる（許可リストを広げない）
        ("worker", {"pushguard_allow": "bad!, ghe.example.com, evil/../x, https://github.com/acme/, a_b"}, []),
        ("worker", {"pushguard_allow": "one\ntwo"}, ["github.com/one/", "github.com/two/"]),  # 改行は区切り（設定の注入にはならない）
        ("worker", {"pushguard_allow": ""}, []),
        ("worker", {"pushguard_allow": 5}, []),
        # 個人の機の既定は残り、答えは足される
        ("applejxd", {"pushguard_allow": "acme"}, ["github.com/applejxd/", "github.com/acme/"]),
    ],
)
def test_git_config_expands_the_pushguard_allow_answer(tmp_path, username, data, allows):
    """会社機が chezmoi init で答えた pushguard_allow は、検証してから [pushguard] allow へ展開する（org 名を repo に書かない）。"""
    context = {"chezmoi": {"os": "linux", "destDir": str(tmp_path), "username": username}, **data}
    rendered = execute_with_context(ROOT / "home" / "dot_config" / "git" / "config.tmpl", context, dict(os.environ))
    assert re.findall(r"^\tallow = (.+)$", rendered, re.MULTILINE) == allows
    assert ("\n[pushguard]\n" in rendered) is bool(allows)


def test_git_user_is_still_rendered_once_on_windows(tmp_path):
    """Windows でも、BW_SESSION が無い間と展開済みの後は user を描画しない。"""
    assert ".config/git/user" in render(home=str(tmp_path), os_name="windows")
    (tmp_path / ".config" / "git").mkdir(parents=True)
    (tmp_path / ".config" / "git" / "user").write_text("x", encoding="utf-8")
    assert ".config/git/user" in render(home=str(tmp_path), os_name="windows", bw_session="s")




@pytest.mark.parametrize(
    ("os_name", "ignored"), [("linux", False), ("windows", True), ("darwin", True)]
)
def test_pi_sandbox_runner_is_linux_only(tmp_path, os_name, ignored):
    """pi-sandbox-runner は bwrap を呼ぶので Linux (Ubuntu / WSL) 専用。シェル (pib-shell)・設定も配らない。"""
    rendered = render(home=str(tmp_path), os_name=os_name)
    targets = (
        ".local/bin/pi-sandbox-runner",
        ".local/bin/pib",
        ".local/bin/pib-shell",
        ".local/bin/pib-handoff",
        ".local/bin/ph",
        ".config/pi-sandbox",
        ".config/pi-sandbox/**",
        ".pi/agent/local-packages/pi-sandbox-toggle",
        ".pi/agent/local-packages/pi-sandbox-toggle/**",
    )
    for target in targets:
        assert (target in rendered) is ignored, target


@pytest.mark.parametrize(
    ("os_name", "ignored"), [("linux", False), ("windows", True), ("darwin", True)]
)
def test_pi_t3_is_linux_only(tmp_path, os_name, ignored):
    """bash 版 pi-t3 は shellenv.sh を読むため Linux 専用 (Windows は pi-t3.cmd を配る)。"""
    rendered = render(home=str(tmp_path), os_name=os_name)
    assert (".local/bin/pi-t3" in rendered) is ignored


@pytest.mark.parametrize(
    ("os_name", "ignored"), [("windows", False), ("linux", True), ("darwin", True)]
)
def test_pi_t3_cmd_is_windows_only(tmp_path, os_name, ignored):
    """Windows 版 pi-t3.cmd / pi-self-update.ps1 は Windows にだけ配り、Unix では除外する。"""
    rendered = render(home=str(tmp_path), os_name=os_name)
    assert (".local/bin/pi-t3.cmd" in rendered) is ignored
    assert (".local/bin/pi-self-update.ps1" in rendered) is ignored


@pytest.mark.parametrize(
    ("os_name", "ignored"), [("linux", False), ("darwin", False), ("windows", True)]
)
def test_zeno_server_wrapper_is_unix_only(tmp_path, os_name, ignored):
    """zeno-server-wrapper は zsh の zeno.zsh 用なので Unix 専用。"""
    rendered = render(home=str(tmp_path), os_name=os_name)
    assert (".local/bin/zeno-server-wrapper" in rendered) is ignored


@pytest.mark.parametrize("os_name", ["linux", "windows", "darwin"])
def test_t3_usage_status_package_is_never_ignored(tmp_path, os_name):
    """T3 Code に費用とキャッシュヒット率を出す拡張は OS を問わず配る (pi-sandbox-toggle と違い、除外しない)。"""
    rendered = render(home=str(tmp_path), os_name=os_name)
    assert not [line for line in rendered if "t3-usage-status" in line]
    assert not [line for line in rendered if "pi-worktree-trust" in line]


SHELL_PLUGINS = {
    ".z": ("git-repo", "https://github.com/rupa/z.git"),
    ".zinit/bin": ("git-repo", "https://github.com/zdharma-continuum/zinit.git"),
    ".bash_it": ("git-repo", "https://github.com/Bash-it/bash-it.git"),
    ".tmux/plugins/tpm": ("git-repo", "https://github.com/tmux-plugins/tpm.git"),
    ".vim/colors/iceberg.vim": (
        "file",
        "https://raw.githubusercontent.com/cocopon/iceberg.vim/master/colors/iceberg.vim",
    ),
}
SHELL_RC_FILES = (
    "home/dot_config/shell/shellrc.sh.tmpl",
    "home/dot_zshrc.tmpl",
    "home/dot_bashrc",
)


def render_external(
    *,
    home: Path,
    os_name: str = "linux",
    raspi: bool = False,
    arch: str = "amd64",
) -> dict:
    # is_raspi は共有テンプレートの上書き用キー (実機の判定に依らず固定する)
    context = {
        "chezmoi": {"os": os_name, "homeDir": str(home), "arch": arch},
        "is_raspi": raspi,
    }
    return tomllib.loads(execute_with_context(EXTERNAL_TEMPLATE, context, dict(os.environ)))








@pytest.mark.parametrize("os_name", ["linux", "darwin"])
def test_shell_plugins_are_cloned_by_apply(tmp_path, os_name):
    """シェル起動時に clone していたものを apply 側で取得する。"""
    externals = render_external(home=tmp_path, os_name=os_name)
    assert set(externals) == set(SHELL_PLUGINS)
    for target, (kind, url) in SHELL_PLUGINS.items():
        assert externals[target]["type"] == kind
        assert externals[target]["url"] == url


def test_only_vim_colorscheme_is_fetched_on_windows(tmp_path):
    """Windows native には zsh / bash / tmux の rc を配らない。~/.vimrc は配るので iceberg.vim だけ取得する。"""
    externals = render_external(home=tmp_path, os_name="windows")
    kind, url = SHELL_PLUGINS[".vim/colors/iceberg.vim"]
    assert set(externals) == {".vim/colors/iceberg.vim"}
    assert externals[".vim/colors/iceberg.vim"]["type"] == kind
    assert externals[".vim/colors/iceberg.vim"]["url"] == url


def test_existing_vim_colorscheme_is_left_alone_on_windows(tmp_path):
    colorscheme = tmp_path / ".vim/colors/iceberg.vim"
    colorscheme.parent.mkdir(parents=True)
    colorscheme.write_text("", encoding="utf-8")
    assert render_external(home=tmp_path, os_name="windows") == {}


EXISTING_PLUGIN_CASES = [
    # 既存の clone。宣言すると初回 apply で git pull が走る
    *(
        pytest.param(target, "dir", id=f"{target}-clone")
        for target, (kind, _) in SHELL_PLUGINS.items()
        if kind == "git-repo"
    ),
    # rupa/z 既定のデータファイル ~/.z。宣言すると chezmoi が消してから pull に失敗する
    pytest.param(".z", "file", id=".z-data-file"),
    pytest.param(".vim/colors/iceberg.vim", "file", id="iceberg.vim"),
]


@pytest.mark.parametrize(("target", "kind"), EXISTING_PLUGIN_CASES)
def test_existing_plugin_paths_are_left_alone(tmp_path, target, kind):
    """既に在るパスは宣言しない。

    git-repo は既存ディレクトリに初回 apply で git pull を走らせ、
    失敗 (bash-it update 後の detached HEAD など) すると apply が毎回止まる。
    ファイルがあれば chezmoi はそれを消した上で pull に失敗する
    (rupa/z 既定のデータファイル ~/.z が消える)。
    """
    path = tmp_path / target
    if kind == "dir":
        (path / ".git").mkdir(parents=True)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    externals = render_external(home=tmp_path)
    assert target not in externals
    assert set(externals) == set(SHELL_PLUGINS) - {target}


@pytest.mark.parametrize("rc_file", SHELL_RC_FILES)
def test_shell_rc_does_not_clone(rc_file):
    """シェルの起動をネットワークと書き込み失敗に依存させない。"""
    assert "git clone" not in (ROOT / rc_file).read_text(encoding="utf-8")


def render_config(*, path_dir: Path | None = None, existing_config: str | None = None) -> str:
    """`.chezmoi.toml.tmpl` を --init で描画する。

    ``path_dir`` を渡すと PATH をそのディレクトリだけに差し替えるので、
    ``lookPath`` が何を見つけるかをテスト側で決められる。

    実機の chezmoi 設定は読ませない（空の設定、または ``existing_config`` の内容を
    ``--config`` で渡す）。実機の設定には ``[hooks.read-source-state.pre]``（``sh`` を呼ぶ）が
    あり、PATH を差し替えると ``sh`` が見つからず落ちる。設定のある機械でだけ落ちる
    （CI では設定が無いので通る）のを防ぐ。
    """
    chezmoi = chezmoi_bin()
    env = dict(os.environ)
    if path_dir is not None:
        env["PATH"] = str(path_dir)
    with tempfile.TemporaryDirectory() as config_dir:
        cfg_path = Path(config_dir) / "chezmoi.toml"
        if existing_config is not None:
            cfg_path.write_text(existing_config, encoding="utf-8")
        else:
            cfg_path.write_text("", encoding="utf-8")
        result = subprocess.run(
            [chezmoi, "--source", str(ROOT), "--config", str(cfg_path), "execute-template", "--init"],
            input=CONFIG_TEMPLATE.read_text(encoding="utf-8"),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=env,
        )
    assert result.returncode == 0, result.stderr
    return result.stdout


def fake_executables(directory: Path, names: list[str]) -> Path:
    bin_dir = directory / "bin"
    bin_dir.mkdir()
    for name in names:
        target = bin_dir / name
        target.write_text("#!/bin/sh\n", encoding="utf-8")
        target.chmod(target.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def interpreter_command(rendered: str) -> str:
    lines = rendered.splitlines()
    index = lines.index("[interpreters.py]")
    return lines[index + 1].strip()


@pytest.mark.skipif(os.name == "nt", reason="Unix の lookPath による python3.x 探索の試験 (Windows は py -3 固定)")
@pytest.mark.parametrize(
    ("available", "expected"),
    [
        (["python3", "python3.11"], 'command = "python3.11"'),
        (["python3", "python3.11", "python3.13"], 'command = "python3.13"'),
        (["python3.12", "python3.14"], 'command = "python3.14"'),
    ],
)
def test_interpreter_prefers_newest_versioned_python(tmp_path, available, expected):
    """PATH に 3.11 以上があれば、その中で最も新しいものを使う。

    system の python3 が 3.10 以下だと modify script が
    `No module named 'tomllib'` で落ち、apply 全体が止まるため。
    バージョン無しの `python3` だけの場合は shim へ倒す
    (下の test_interpreter_falls_back_to_shim_without_modern_python)。
    """
    bin_dir = fake_executables(tmp_path, available)
    assert interpreter_command(render_config(path_dir=bin_dir)) == expected


@pytest.mark.skipif(os.name == "nt", reason="Unix の lookPath による shim フォールバックの試験 (Windows は py -3 固定)")
@pytest.mark.parametrize("available", [[], ["python3"], ["python3", "python3.10"]])
def test_interpreter_falls_back_to_shim_without_modern_python(tmp_path, available):
    """3.11 以上が PATH に無ければ、005 が張る shim の絶対パスを指す。

    この設定が焼かれるのは `chezmoi init` の瞬間で、まっさらな機械では
    まだ 3.11 以上が無い。後から uv で入る Python は PATH に出ないので、
    `python3` を指したままだと modify script が全滅する
    (素の Ubuntu で実測: 残差分 16 件すべて modify)。
    `python3` が 3.10 の Ubuntu 22.04 でも同じ結末になる。
    """
    bin_dir = fake_executables(tmp_path, available)
    command = interpreter_command(render_config(path_dir=bin_dir))
    assert command.endswith('/.local/bin/chezmoi-python3"'), command
    # chezmoi は直接 exec するので、~ ではなく絶対パスである必要がある
    assert 'command = "/' in command, command

    # 設定側と用意する側 (005) のパス一致は
    # test/agents/test_python_requirement.py が検査する (同じことを二度書かない)


def test_config_does_not_persist_proxy_credentials(monkeypatch):
    """プロキシの URL (認証情報を含みうる) を、chezmoi.toml の [data] へ平文で残さない。no_proxy は残る。"""
    monkeypatch.setenv("http_proxy", "http://user:s3cret@proxy.example:8080")
    monkeypatch.setenv("https_proxy", "http://user:s3cret@proxy.example:8080")
    rendered = render_config()
    assert "s3cret" not in rendered
    assert "http_proxy =" not in rendered and "https_proxy =" not in rendered
    assert "no_proxy =" in rendered


DEFAULT_NO_PROXY = "localhost,127.0.0.1,::1,.local,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"


def test_config_preserves_existing_data_with_types_on_init(tmp_path, monkeypatch):
    """既存 chezmoi.toml の [data] に手動設定したキーが、型を保ったまま chezmoi init で温存される。"""
    monkeypatch.delenv("no_proxy", raising=False)
    chezmoi = chezmoi_bin()
    dest = tmp_path / "dest"
    dest.mkdir()
    cfg = tmp_path / "chezmoi.toml"
    state = tmp_path / "state.boltdb"
    cfg.write_text(
        """[data]
work = true
is_raspi = false
no_sudo = true
custom_str = "hello \\"world\\""
custom_int = 42
custom_list = ["alpha", "beta"]

[data.nested]
enabled = true
label = "lab"
""",
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            chezmoi,
            "--source",
            str(ROOT),
            "--destination",
            str(dest),
            "--config",
            str(cfg),
            "--persistent-state",
            str(state),
            "init",
            "--force",
            "--no-tty",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    parsed = tomllib.loads(cfg.read_text(encoding="utf-8"))
    data = parsed["data"]
    assert data["work"] is True
    assert data["is_raspi"] is False
    assert data["no_sudo"] is True
    assert data["custom_str"] == 'hello "world"'
    assert data["custom_int"] == 42
    assert data["custom_list"] == ["alpha", "beta"]
    assert data["nested"] == {"enabled": True, "label": "lab"}
    assert data["no_proxy"] == DEFAULT_NO_PROXY


def test_config_no_proxy_precedence_env_over_existing_over_default(monkeypatch):
    """no_proxy は 環境変数 > 既存 [data] > 既定値 の 3 段階で解決される。"""
    # 1. 既定値（環境変数なし・既存 [data] なし）
    monkeypatch.delenv("no_proxy", raising=False)
    parsed_default = tomllib.loads(render_config())
    assert parsed_default["data"]["no_proxy"] == DEFAULT_NO_PROXY

    # 2. 既存 [data] を温存（環境変数なし・既存 [data] あり）
    existing = '[data]\nno_proxy = "localhost,custom.internal"\nwork = true\n'
    parsed_existing = tomllib.loads(render_config(existing_config=existing))
    assert parsed_existing["data"]["no_proxy"] == "localhost,custom.internal"
    assert parsed_existing["data"]["work"] is True

    # 3. 環境変数が最優先（環境変数あり・既存 [data] あり）
    monkeypatch.setenv("no_proxy", "localhost,from-env.local")
    parsed_env = tomllib.loads(render_config(existing_config=existing))
    assert parsed_env["data"]["no_proxy"] == "localhost,from-env.local"
    assert parsed_env["data"]["work"] is True


def test_config_strips_legacy_proxy_keys_from_existing_data(monkeypatch):
    """既存 [data] に古い http_proxy / https_proxy（大文字小文字問わず）が残っていても平文出力せず除去する。"""
    monkeypatch.delenv("no_proxy", raising=False)
    existing = """[data]
work = true
http_proxy = "http://user:legacy_secret_1@proxy.example:8080"
https_proxy = "https://user:legacy_secret_2@proxy.example:8080"
HTTP_PROXY = "http://user:legacy_secret_3@proxy.example:8080"
HTTPS_PROXY = "https://user:legacy_secret_4@proxy.example:8080"
ALL_PROXY = "socks5://user:legacy_secret_5@proxy.example:1080"
"""
    rendered = render_config(existing_config=existing)
    for token in ("legacy_secret_1", "legacy_secret_2", "legacy_secret_3", "legacy_secret_4", "legacy_secret_5"):
        assert token not in rendered
    parsed = tomllib.loads(rendered)
    data = parsed["data"]
    assert data["work"] is True
    for key in data:
        assert key.lower() not in {"http_proxy", "https_proxy", "all_proxy"}


def test_config_fresh_init_without_existing_file_produces_valid_toml(tmp_path, monkeypatch):
    """既存の chezmoi.toml が全く無いまっさらな環境（初回 init）でも正常に描画でき tomllib.loads が通る。"""
    monkeypatch.delenv("no_proxy", raising=False)
    chezmoi = chezmoi_bin()
    dest = tmp_path / "dest"
    dest.mkdir()
    cfg = tmp_path / "nonexistent-dir" / "chezmoi.toml"
    state = tmp_path / "state.boltdb"
    assert not cfg.exists()

    result = subprocess.run(
        [
            chezmoi,
            "--source",
            str(ROOT),
            "--destination",
            str(dest),
            "--config",
            str(cfg),
            "--persistent-state",
            str(state),
            "init",
            "--force",
            "--no-tty",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert cfg.is_file()
    parsed = tomllib.loads(cfg.read_text(encoding="utf-8"))
    assert parsed["data"] == {"no_proxy": DEFAULT_NO_PROXY}


@pytest.mark.parametrize(
    ("username", "ignored"),
    [("applejxd", False), (r"DOMAIN\applejxd", False), ("worker", True)],
)
def test_search_core_and_imozuru_are_not_deployed_to_bedrock_users(tmp_path, username, ignored):
    """制約のある環境用 (Bedrock) は検索を AgentCore に一本化する。自作の検索の核と、それに依存する imozuru は個人用だけに配る。"""
    rendered = render(home=str(tmp_path), username=username)

    assert (".config/agents/websearch/" in rendered) is ignored
    assert (".config/agents/xsearch/" in rendered) is ignored
    assert (".agents/skills/imozuru/" in rendered) is ignored
    assert (".agents/skills/imozuru/**" in rendered) is ignored


@pytest.mark.parametrize(
    ("username", "ignored"),
    [("applejxd", False), (r"DOMAIN\applejxd", False), ("worker", True)],
)
def test_imozuru_youtube_script_is_only_for_the_personal_pc(tmp_path, username, ignored):
    """yt-dlp で YouTube の字幕を取るスクリプトは、個人の PC (applejxd) だけに配る。制約のある環境の機にはスクリプト自体を配らない。"""
    rendered = render(home=str(tmp_path), username=username)

    assert (".agents/skills/imozuru/scripts/fetch_youtube.py" in rendered) is ignored
    # fetch.py 自体は YouTube を通さないので、これは Bedrock 側の除外 (スキルごと) だけが効く
    assert (".agents/skills/imozuru/scripts/fetch.py" in rendered) is False


def test_agents_skills_are_deployed_except_the_orca_store(tmp_path):
    """~/.agents/skills は自作 skill の置き場。Orca の skill ストアだけを除き、`.agents` を丸ごと除外しない。

    丸ごと除外すると、自作 skill が配備されないまま、.chezmoiremove が旧い置き場 (~/.claude/skills) を消す。
    """
    lines = render(home=str(tmp_path), username="applejxd")
    assert ".agents" not in lines
    assert ".agents/**" not in lines
    assert ".agents/skills" not in lines
    assert ".agents/skills/**" not in lines

    own = sorted(p.name for p in (ROOT / "home" / "dot_agents" / "skills").iterdir() if p.is_dir())
    assert own, "自作 skill が見つからない"
    for name in own:
        assert f".agents/skills/{name}" not in lines, name
        assert f".agents/skills/{name}/**" not in lines, name

    for name in ("computer-use", "orca-cli", "orchestration"):
        assert f".agents/skills/{name}" in lines, name
        assert f".agents/skills/{name}/**" in lines, name
        assert name not in own, f"Orca の skill と同名の自作 skill: {name}"
    assert ".agents/.skill-lock.json" in lines


@pytest.mark.parametrize("username", ["applejxd", r"DOMAIN\applejxd", "worker"])
def test_tachy_v2_package_is_deployed_with_the_skill_for_every_user(tmp_path, username):
    """tachy v2（`scripts/tachy_cli.py` と `scripts/tachy/` パッケージ）は ai-pr-pipeline スキルの一部として配備される。

    スキル配下は ignore に載らず、パッケージの中身は変換を要さない素の `.py`（`.tmpl`・属性接頭辞なし）で、
    `__pycache__` だけが配備から外れる。
    """
    lines = render(home=str(tmp_path), username=username)
    for pattern in (".agents/skills/ai-pr-pipeline", ".agents/skills/ai-pr-pipeline/**", ".agents/skills/ai-pr-pipeline/scripts",
                    ".agents/skills/ai-pr-pipeline/scripts/tachy", ".agents/skills/ai-pr-pipeline/scripts/tachy/**",
                    ".agents/skills/ai-pr-pipeline/scripts/tachy_cli.py"):
        assert pattern not in lines, pattern
    assert "**/__pycache__" in lines

    scripts = ROOT / "home" / "dot_agents" / "skills" / "ai-pr-pipeline" / "scripts"
    names = sorted(p.name for p in (scripts / "tachy").iterdir() if p.is_file())
    for required in ("__init__.py", "cli.py", "common.py", "config.py", "forge.py", "auth.py", "gate.py", "bundle.py", "onboard.py"):
        assert required in names, required
    assert all(n.endswith(".py") for n in names), names  # `.tmpl` や `executable_` 接頭辞のファイルが混ざらない
    assert (scripts / "tachy_cli.py").is_file()


# ─── 会社 PC の判定 (is-work) ───────────────────────────────────────────


def render_is_work(username: str, data: dict | None = None) -> str:
    """共有テンプレート ``is-work`` を描画する (``"true"`` / ``"false"``)。"""
    chezmoi = chezmoi_bin()
    context = json.dumps(json.dumps({"chezmoi": {"username": username}, **(data or {})}))
    template = "{{ with " + context + ' | fromJson }}{{ includeTemplate "is-work" . }}{{ end }}'
    done = subprocess.run(
        [chezmoi, "--source", str(ROOT), "execute-template", template],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.mark.parametrize(
    ("username", "data", "expected"),
    [
        ("applejxd", None, "false"),
        ("APPLEJXD", None, "false"),
        (r"DOMAIN\applejxd", None, "false"),
        ("worker", None, "true"),
        (r"CORP\worker", None, "true"),
        # chezmoi.toml の [data] work で上書きできる (自動の判定が合わない機のため)
        ("applejxd", {"work": True}, "true"),
        ("worker", {"work": False}, "false"),
    ],
)
def test_is_work_follows_the_personal_username_unless_overridden(username, data, expected):
    assert render_is_work(username, data) == expected


@pytest.mark.parametrize(
    ("os_name", "username", "data", "ignored"),
    [
        ("linux", "applejxd", None, False),
        ("windows", "applejxd", None, False),
        ("darwin", "applejxd", None, True),
        ("linux", "worker", None, True),
        ("windows", "worker", None, True),
        ("linux", "applejxd", {"work": True}, True),
        ("linux", "worker", {"work": False}, False),
    ],
)
def test_codex_config_is_deployed_only_to_personal_linux_and_windows(tmp_path, os_name, username, data, ignored):
    """Codex は家の機の Linux / Windows だけに入れる。設定 (~/.codex/config.toml) も同じ範囲にだけ配る。"""
    rendered = render(home=str(tmp_path), username=username, os_name=os_name, data=data)

    assert (".codex" in rendered) is ignored
    assert (".codex/**" in rendered) is ignored


# 実機の chezmoi に読ませる除外の一覧の対象。(置く場所) -> (os, 会社の機か, applejxd のユーザー名か) から「配るべきか」を返す。
# 期待は docs の仕様 (検索の核は is-work でない機、PersonalShell は applejxd の Windows、Gemini の指示は家の Linux / Windows) から導く
REAL_CHEZMOI_TARGETS = {
    ".config/agents/websearch/mcp_server.py": lambda os_name, work, personal: not work,
    ".config/agents/xsearch/mcp_server.py": lambda os_name, work, personal: not work,
    # Gemini / agy の指示は、agy を入れる家の機 (Linux / Windows) だけ
    ".gemini/GEMINI.md": lambda os_name, work, personal: not work and os_name != "darwin",
    ".config/agents/env_check.py": lambda os_name, work, personal: True,  # 対照。全機に配る (Windows は `.config/*` を除外してから戻す)
    # PowerShell は Windows だけ。個人用のモジュールは applejxd のユーザー名の機だけ (他の機には配らない)
    ".config/powershell/profile.ps1": lambda os_name, work, personal: os_name == "windows",
    ".config/powershell/modules/ShellGit/ShellGit.psm1": lambda os_name, work, personal: os_name == "windows",
    ".config/powershell/modules/PersonalShell/PersonalShell.psm1": lambda os_name, work, personal: os_name == "windows" and personal,
}
OS_USERS = [
    ("windows", "applejxd", None),
    ("windows", "worker", None),
    ("windows", "applejxd", {"work": True}),
    ("windows", "worker", {"work": False}),
    ("linux", "applejxd", None),
    ("linux", "worker", None),
    ("darwin", "applejxd", None),
    ("darwin", "worker", None),
]
PERSONAL_USERNAME = re.compile(r"(?i)(^|\\)applejxd$")


@pytest.mark.parametrize(("os_name", "username", "data"), OS_USERS)
def test_retired_agy_files_are_scheduled_for_removal(tmp_path, os_name, username, data):
    """Windows の `.config/*` を含む実際の除外の一覧で、旧配備先が削除対象になることを確認する。"""
    targets = {
        ".pi/agent/agents/agy-exec.md": "dot_pi/agent/agents/agy-exec.md.tmpl",
        ".config/agents/agy_exec.py": "dot_config/agents/agy_exec.py",
    }
    source = tmp_path / "src"
    source.mkdir()
    destination = tmp_path / "dst"
    home_source = ROOT / "home"
    for target, old_source in targets.items():
        assert not (home_source / old_source).exists()
        path = destination / target
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("old", encoding="utf-8")
    shutil.copyfile(home_source / ".chezmoiremove", source / ".chezmoiremove")
    (source / ".chezmoiignore").write_text(
        "\n".join(sorted(render(home=str(destination), username=username, os_name=os_name, data=data))) + "\n", encoding="utf-8"
    )
    config = tmp_path / "chezmoi.toml"
    config.touch()

    done = subprocess.run(
        [
            chezmoi_bin(), "--source", str(source), "--destination", str(destination),
            "--config", str(config), "--persistent-state", str(tmp_path / "state.boltdb"), "status",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert done.returncode == 0, done.stderr
    deleted = {line[3:] for line in done.stdout.splitlines() if line[1:3] == "D "}
    assert deleted == set(targets)


@pytest.mark.parametrize(("os_name", "username", "data"), OS_USERS)
def test_agents_scripts_are_managed_by_real_chezmoi_only_where_intended(tmp_path, os_name, username, data):
    """描画した除外の一覧を、実機の chezmoi (`managed`) に読ませる。文字列の有無では見えない `!` の優先も含めて確かめる。

    chezmoi は `!` の戻しを、順序に関わらず後ろの通常の除外より優先する。戻しを無条件に書くと、会社の Windows 機で
    検索の核 (websearch・xsearch) の除外が打ち消された (2026-12-20 に発見)。
    """
    source = tmp_path / "src"
    for target in REAL_CHEZMOI_TARGETS:
        path = source / ("dot_" + target[1:])  # `.config/x` -> `dot_config/x`、`.gemini/x` -> `dot_gemini/x`
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    (source / ".chezmoiignore").write_text(
        "\n".join(sorted(render(home=str(tmp_path), username=username, os_name=os_name, data=data))) + "\n", encoding="utf-8"
    )
    config = tmp_path / "chezmoi.toml"
    config.write_text("", encoding="utf-8")

    done = subprocess.run(
        [chezmoi_bin(), "--source", str(source), "--destination", str(tmp_path / "dst"), "--config", str(config), "managed"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert done.returncode == 0, done.stderr
    targets = set(done.stdout.split())
    work = render_is_work(username, data) == "true"
    personal = PERSONAL_USERNAME.search(username) is not None
    expected = {t: want(os_name, work, personal) for t, want in REAL_CHEZMOI_TARGETS.items()}
    wrong = {t: (t in targets, expected[t]) for t in REAL_CHEZMOI_TARGETS if (t in targets) != expected[t]}
    assert not wrong, f"{os_name} {username} {data}: (実際に配る, 配るべき) が食い違う: {wrong}"


@pytest.mark.parametrize(("os_name", "username", "data"), OS_USERS)
def test_no_unignore_line_is_cancelled_by_a_plain_ignore_line(tmp_path, os_name, username, data):
    """`!X` と通常の `X` が同じ一覧に並ぶと、chezmoi は `!` を優先して除外を打ち消す (順序は無関係)。

    一覧を描画した結果で、そうした組が無いことを全 OS・全ユーザー種で見る。見るのは次の 2 つ。
    完全に同じ行の組と、`!X/**` の下にある、ワイルドカードを含まない通常の除外 (`X/y/`)。
    `**/__pycache__` のようなワイルドカードの除外との重なりは見ない (実機の chezmoi で見る上の試験に足す)。
    """
    lines = render(home=str(tmp_path), username=username, os_name=os_name, data=data)
    plain = {line for line in lines if not line.startswith("!") and not line.startswith("#")}
    cancelled = set()
    for line in lines:
        if not line.startswith("!"):
            continue
        target = line[1:]
        if target in plain:  # 完全に同じ行
            cancelled.add((target, target))
        if target.endswith("/**"):  # `!X/**` は、X の下にある通常の除外 (ワイルドカードを含まないもの) も打ち消す
            cancelled.update((target, q) for q in plain if q.startswith(target[:-2]) and "*" not in q[len(target) - 2 :])
    cancelled = sorted(cancelled)
    assert not cancelled, f"{os_name} {username} {data}: 戻しが通常の除外で打ち消される: {cancelled}"


@pytest.mark.parametrize(
    ("username", "data", "ignored"),
    [
        ("applejxd", None, False),
        ("worker", None, True),
        ("applejxd", {"work": True}, True),
        ("worker", {"work": False}, False),
    ],
)
def test_personal_only_skills_follow_is_work(
    tmp_path, username, data, ignored
):
    rendered = render(home=str(tmp_path), username=username, data=data)
    assert (".agents/skills/imozuru/" in rendered) is ignored


def test_pi_prompts_are_deployed_on_windows_and_linux_without_unignoring_the_removed_harness(tmp_path):
    """/fleet・/stepback・/plan は Windows と Linux に配る。撤去した自作ハーネスは戻さない。"""
    windows = render(home=str(tmp_path), os_name="windows")
    linux = render(home=str(tmp_path), os_name="linux")
    for rendered in (windows, linux):
        assert not {".pi/agent/prompts/", ".pi/agent/prompts/**"} & rendered
    # settings / keybindings / AGENTS.md の .pi/ は Windows にも配る (丸ごとの除外は無い)
    assert ".pi/" not in windows and ".pi/**" not in windows
    assert ".config/*" in windows
    for rendered in (windows, linux):
        assert "!.config/pi/" not in rendered
        assert not [line for line in rendered if "opencode" in line or "pis" in line.split("/")]


@pytest.mark.parametrize("os_name", ["linux", "darwin", "windows"])
@pytest.mark.parametrize(
    ("username", "data"),
    [
        ("applejxd", None),
        (r"DOMAIN\applejxd", None),
        ("worker", None),
        (r"CORP\worker", None),
        ("applejxd", {"work": True}),
        ("worker", {"work": False}),
    ],
)
def test_mise_declares_gitleaks_pinned_on_all_os_matching_repo_mise_toml(os_name, username, data):
    """全 OS・個人/会社を問わずグローバル mise 設定に gitleaks を宣言し、リポジトリ直下 mise.toml と版を揃える。"""
    repo_mise = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))
    expected_version = repo_mise["tools"]["gitleaks"]
    assert isinstance(expected_version, str) and expected_version != "latest"

    parsed = render_mise_config(os_name=os_name, username=username, data=data)
    assert parsed["tools"].get("gitleaks") == expected_version


# ─── Gitea CLI (gt / http:gt via dl.gitea.com) ───────────────────────────

MISE_CONFIG_TEMPLATE = ROOT / "home" / "dot_config" / "mise" / "config.toml.tmpl"
GITEA_CLI_TOOL = "http:gt"
GITEA_CLI_PLATFORMS = {
    "linux-x64": (
        "https://dl.gitea.com/gitea-cli/2.0.0/gitea-cli-2.0.0-linux-amd64",
        "sha256:228cc69be2089a4bba06762b262fd61fdc6ce95d92e01e2bce1c29465bbb498e",
    ),
    "linux-arm64": (
        "https://dl.gitea.com/gitea-cli/2.0.0/gitea-cli-2.0.0-linux-arm64",
        "sha256:40267c0d907501843a9fefc1a79ff589716d3ea65f8e92e1821be1d579808282",
    ),
    "macos-x64": (
        "https://dl.gitea.com/gitea-cli/2.0.0/gitea-cli-2.0.0-darwin-amd64",
        "sha256:b693908f1938530f556a854a136804af731929cb34d78fff8867f0ae7534e36c",
    ),
    "macos-arm64": (
        "https://dl.gitea.com/gitea-cli/2.0.0/gitea-cli-2.0.0-darwin-arm64",
        "sha256:5ab926446c03071bfddcc93b32f9a7a4bb5f7b440eaf9bc1bb03823ee35adc75",
    ),
    "windows-x64": (
        "https://dl.gitea.com/gitea-cli/2.0.0/gitea-cli-2.0.0-windows-amd64.exe",
        "sha256:ffc7599795623319f4b9c51d0482168c2324cc4282ee6584e528db46da8c41d0",
    ),
    "windows-arm64": (
        "https://dl.gitea.com/gitea-cli/2.0.0/gitea-cli-2.0.0-windows-arm64.exe",
        "sha256:5c570c76f3c70646249612ada3d0d5b79a3c1cec3de41f0fac5a58a2520a8a56",
    ),
}


def render_mise_config(*, os_name: str, username: str = "applejxd", data: dict | None = None) -> dict:
    context = {
        "chezmoi": {"os": os_name, "username": username},
        "is_raspi": False,
        **(data or {}),
    }
    rendered = execute_with_context(MISE_CONFIG_TEMPLATE, context, dict(os.environ))
    return tomllib.loads(rendered)


@pytest.mark.parametrize("os_name", ["linux", "darwin", "windows"])
@pytest.mark.parametrize(
    ("username", "data"),
    [
        ("applejxd", None),
        (r"DOMAIN\applejxd", None),
        ("worker", {"work": False}),
        ("worker", None),
        (r"CORP\worker", None),
        ("applejxd", {"work": True}),
    ],
)
def test_mise_declares_gitea_cli_for_all_profiles_on_all_os(os_name, username, data):
    """全プロファイル・全 OS で公式 dl.gitea.com (http:gt v2.0.0) と 6 プラットフォームの URL・checksum を宣言する。"""
    parsed = render_mise_config(os_name=os_name, username=username, data=data)
    assert "forgejo:gitea/cli" not in parsed["tools"]
    tool = parsed["tools"][GITEA_CLI_TOOL]
    assert tool["bin"] == "gt"
    assert tool["version"] == "2.0.0"
    platforms = tool["platforms"]
    assert set(platforms) == set(GITEA_CLI_PLATFORMS)
    for platform, (url, checksum) in GITEA_CLI_PLATFORMS.items():
        assert platforms[platform]["url"] == url
        assert platforms[platform]["checksum"] == checksum


def test_mise_windows_emits_common_settings_and_uses_default_exe_shim_mode():
    """Windows も共通 [settings] を持ち、mise-shim.exe 同梱に合わせて既定 exe モードを使う。"""
    for username in ("applejxd", "worker"):
        win = render_mise_config(os_name="windows", username=username)
        assert win["settings"].get("experimental") is True
        assert win["settings"].get("sops", {}).get("age_key_file") == "~/.config/sops/age/keys.txt"
        assert "windows_shim_mode" not in win["settings"]
        assert "python" not in win["settings"]
        for unix_os in ("linux", "darwin"):
            ux = render_mise_config(os_name=unix_os, username=username)
            assert "windows_shim_mode" not in ux["settings"]


def test_mise_miserc_is_wsl_only_and_ignores_mnt(tmp_path):
    """miserc.toml はトップレベルで /mnt を無視し、WSL 環境にだけ配布する。"""
    miserc_path = ROOT / "home" / "dot_config" / "mise" / "miserc.toml"
    parsed = tomllib.loads(miserc_path.read_text(encoding="utf-8"))
    assert parsed.get("ignored_config_paths") == ["/mnt"]
    assert "settings" not in parsed

    for username in ("applejxd", "worker"):
        wsl = render(
            home=str(tmp_path),
            os_name="linux",
            osrelease="6.6.87.2-microsoft-standard-WSL2",
            username=username,
        )
        assert ".config/mise/miserc.toml" not in wsl

        native_linux = render(
            home=str(tmp_path),
            os_name="linux",
            osrelease="6.8.0-generic",
            username=username,
        )
        assert ".config/mise/miserc.toml" in native_linux

        mac = render(home=str(tmp_path), os_name="darwin", username=username)
        assert ".config/mise/miserc.toml" in mac

        win = render(home=str(tmp_path), os_name="windows", username=username)
        assert ".config/mise/miserc.toml" in win
        assert "!.config/mise/miserc.toml" not in win


# ─── T3 Code サーバー設定 (~/.t3/userdata/settings.json) ─────────────────


@pytest.mark.parametrize("os_name", ["linux", "darwin", "windows"])
@pytest.mark.parametrize(
    ("username", "data"),
    [
        ("applejxd", None),
        ("worker", None),
        ("applejxd", {"work": True}),
        ("worker", {"work": False}),
    ],
)
def test_t3code_settings_are_ignored_when_userdata_dir_is_missing(tmp_path, os_name, username, data):
    """$HOME/.t3/userdata が不在なら、全 OS・個人/会社を問わず .t3 と .t3/** を両方除外する。"""
    rendered = render(home=str(tmp_path), os_name=os_name, username=username, data=data)
    assert ".t3" in rendered
    assert ".t3/**" in rendered


@pytest.mark.parametrize("os_name", ["linux", "darwin", "windows"])
@pytest.mark.parametrize(
    ("username", "data"),
    [
        ("applejxd", None),
        (r"DOMAIN\applejxd", None),
        ("worker", None),
        (r"CORP\worker", None),
        ("applejxd", {"work": True}),
        ("worker", {"work": False}),
    ],
)
def test_t3code_settings_are_deployed_when_userdata_dir_exists(tmp_path, os_name, username, data):
    """$HOME/.t3/userdata が実在すれば、全 OS・個人/会社を問わず .t3/userdata/settings.json を配布対象に含める。"""
    (tmp_path / ".t3" / "userdata").mkdir(parents=True)
    rendered = render(home=str(tmp_path), os_name=os_name, username=username, data=data)
    assert ".t3" not in rendered
    assert ".t3/**" not in rendered
    assert ".t3/userdata/settings.json" not in rendered


@pytest.mark.parametrize("os_name", ["linux", "darwin", "windows"])
def test_chezmoi_config_generates_read_source_state_pre_hook_on_all_os(tmp_path, os_name):
    """全 OS で [hooks.read-source-state.pre] が生成され、clean_stale_source.py が呼ばれる。"""
    import tomllib

    ctx = json.dumps(
        json.dumps(
            {
                "chezmoi": {
                    "os": os_name,
                    "homeDir": "/home/tester" if os_name != "windows" else "C:/Users/tester",
                    "sourceDir": "/repo/home" if os_name != "windows" else "C:/repo/home",
                    "username": "applejxd",
                }
            }
        )
    )
    tmpl = f"{{{{ with {ctx} | fromJson }}}}{CONFIG_TEMPLATE.read_text(encoding='utf-8')}{{{{ end }}}}"
    cfg_path = tmp_path / "empty.toml"
    cfg_path.write_text("", encoding="utf-8")
    res = subprocess.run(
        [chezmoi_bin(), "--source", str(ROOT), "--config", str(cfg_path), "execute-template", "--init"],
        input=tmpl,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert res.returncode == 0, res.stderr
    parsed = tomllib.loads(res.stdout)
    hook = parsed["hooks"]["read-source-state"]["pre"]
    if os_name == "windows":
        assert hook["command"] == "py"
        assert hook["args"][:4] == ["-3", "-X", "utf8", "-c"]
        assert "clean_stale_source.py" in hook["args"][5]
    else:
        assert hook["command"] == "sh"
        assert ">&2 || true" in hook["args"][1]
        assert "clean_stale_source.py" in hook["args"][3]


# ─── no-sudo 判定・会社機対話 init (--prompt)・121_ubuntu apt upgrade 撤去 ─


NO_SUDO_TEMPLATE = ROOT / "home" / ".chezmoitemplates" / "no-sudo"
UBUNTU_121_TEMPLATE = ROOT / "home" / ".chezmoiscripts" / "100_linux" / "run_once_after_121_ubuntu.sh.tmpl"


def test_no_sudo_precedence_and_work_default(monkeypatch):
    """no-sudo は [data] no_sudo > 環境変数 CHEZMOI_NO_SUDO > sudo 不在 > 会社機既定 の順で決まる。"""
    monkeypatch.delenv("CHEZMOI_NO_SUDO", raising=False)
    env_clean = dict(os.environ)

    def eval_no_sudo(*, os_name="linux", username="applejxd", data=None, env_override=None):
        ctx = {"chezmoi": {"os": os_name, "username": username}, **(data or {})}
        env = dict(env_clean)
        if env_override:
            env.update(env_override)
        return execute_with_context(NO_SUDO_TEMPLATE, ctx, env).strip()

    # 1. 非 Linux は常に空文字
    for non_linux in ("windows", "darwin"):
        assert eval_no_sudo(os_name=non_linux, username="worker", data={"no_sudo": True}) == ""

    # 2. [data] no_sudo が最優先 (環境変数・会社機・sudo 有無に勝つ)
    assert eval_no_sudo(username="applejxd", data={"no_sudo": True}) == "true"
    assert eval_no_sudo(username="worker", data={"no_sudo": False}) == ""
    assert eval_no_sudo(username="worker", data={"no_sudo": False}, env_override={"CHEZMOI_NO_SUDO": "1"}) == ""

    # 3. 環境変数 CHEZMOI_NO_SUDO (0/false/no で無効、その他非空で有効)
    assert eval_no_sudo(username="applejxd", env_override={"CHEZMOI_NO_SUDO": "1"}) == "true"
    assert eval_no_sudo(username="worker", env_override={"CHEZMOI_NO_SUDO": "0"}) == ""
    assert eval_no_sudo(username="worker", env_override={"CHEZMOI_NO_SUDO": "false"}) == ""
    assert eval_no_sudo(username="worker", env_override={"CHEZMOI_NO_SUDO": "NO"}) == ""

    # 4. 会社機 (is-work == "true") は未設定でも既定で true (安全側デフォルト)
    assert eval_no_sudo(username="worker") == "true"
    assert eval_no_sudo(username="applejxd", data={"work": True}) == "true"

    # 5. no-sudo 有効時は 123_tailscale.sh も含め root 系スクリプトが全て除外される
    ignored = render(home="/tmp", os_name="linux", username="applejxd", data={"no_sudo": True})
    for rel in (
        ".chezmoiscripts/100_linux/110_native/",
        ".chezmoiscripts/100_linux/120_wsl.sh",
        ".chezmoiscripts/100_linux/121_ubuntu.sh",
        ".chezmoiscripts/100_linux/123_tailscale.sh",
        ".chezmoiscripts/100_linux/130_shell.sh",
    ):
        assert rel in ignored


def test_ubuntu_121_does_not_run_apt_upgrade():
    """121_ubuntu.sh.tmpl は意図しない OS/ドライバ一括更新を避けるため apt-get upgrade を実行しない。"""
    for username, is_raspi in (("applejxd", False), ("worker", False), ("applejxd", True)):
        ctx = {
            "chezmoi": {
                "os": "linux",
                "username": username,
                "homeDir": "/home/tester",
                "kernel": {"osrelease": "6.8.0-generic"},
            },
            "is_raspi": is_raspi,
            "headless": True,
            "no_sudo": False,
        }
        rendered = execute_with_context(UBUNTU_121_TEMPLATE, ctx, dict(os.environ))
        assert "apt_get_noninteractive update" in rendered
        assert "apt-get upgrade" not in rendered
        assert "apt upgrade" not in rendered


def test_linux_apt_scripts_use_sudo_env_noninteractive_and_suspend_needrestart():
    """Linux の apt 実行スクリプト全 5 本が sudo env で DEBIAN_FRONTEND と needrestart 抑止を渡す。"""
    template_scripts = (
        ROOT / "home" / ".chezmoiscripts" / "100_linux" / "run_once_after_121_ubuntu.sh.tmpl",
        ROOT / "home" / ".chezmoiscripts" / "100_linux" / "run_once_after_123_tailscale.sh.tmpl",
        ROOT / "home" / ".chezmoiscripts" / "100_linux" / "110_native" / "run_once_after_111_microsoft.sh.tmpl",
        ROOT / "home" / ".chezmoiscripts" / "100_linux" / "run_onchange_after_125_mise.sh.tmpl",
    )
    plain_scripts = (
        ROOT / "home" / ".chezmoiscripts" / "100_linux" / "run_once_after_130_shell.sh",
    )
    ctx = {
        "chezmoi": {
            "os": "linux",
            "username": "applejxd",
            "homeDir": "/home/tester",
            "kernel": {"osrelease": "6.8.0-generic"},
        },
        "is_raspi": False,
        "headless": False,
        "no_sudo": False,
    }

    rendered_map: dict[str, str] = {}
    for tmpl in template_scripts:
        rendered_map[tmpl.name] = execute_with_context(tmpl, ctx, dict(os.environ))
    for script in plain_scripts:
        rendered_map[script.name] = script.read_text(encoding="utf-8")

    for name, body in rendered_map.items():
        assert "sudo env" in body, f"{name}: sudo env 経由で非対話変数を渡していません"
        assert "DEBIAN_FRONTEND=noninteractive" in body, f"{name}: DEBIAN_FRONTEND=noninteractive がありません"
        assert "NEEDRESTART_SUSPEND=1" in body, f"{name}: NEEDRESTART_SUSPEND=1 がありません"
        assert "NEEDRESTART_MODE=l" in body, f"{name}: NEEDRESTART_MODE=l がありません"
        assert "UCF_FORCE_CONFFOLD=1" in body, f"{name}: UCF_FORCE_CONFFOLD=1 がありません"
        assert "--force-confdef" in body and "--force-confold" in body, f"{name}: dpkg conffile 非対話オプションがありません"
        assert "sudo apt-get " not in body, f"{name}: 生の sudo apt-get が残っています"
        assert "sudo apt " not in body, f"{name}: 生の sudo apt が残っています"

    # no_sudo=True の 125_mise.sh.tmpl では apt_get_noninteractive が定義も呼び出しもされないこと
    mise_nosudo = execute_with_context(
        ROOT / "home" / ".chezmoiscripts" / "100_linux" / "run_onchange_after_125_mise.sh.tmpl",
        {**ctx, "no_sudo": True},
        dict(os.environ),
    )
    assert "apt_get_noninteractive" not in mise_nosudo
    assert "sudo env" not in mise_nosudo


def test_config_work_init_prompt_supports_no_sudo_and_work_pi_profile(tmp_path, monkeypatch):
    """会社機の chezmoi.toml.tmpl は --prompt で no_sudo / work_pi_profile を再設定でき、非対話では安全に既存値維持・フォールバックする。"""
    monkeypatch.delenv("no_proxy", raising=False)
    chezmoi = chezmoi_bin()
    dest = tmp_path / "dest"
    dest.mkdir()
    cfg = tmp_path / "chezmoi.toml"
    state = tmp_path / "state.boltdb"

    def run_init(*extra_args: str) -> dict:
        res = subprocess.run(
            [
                chezmoi,
                "--source",
                str(ROOT),
                "--destination",
                str(dest),
                "--config",
                str(cfg),
                "--persistent-state",
                str(state),
                "init",
                "--force",
                *extra_args,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert res.returncode == 0, res.stderr
        return tomllib.loads(cfg.read_text(encoding="utf-8"))["data"]

    # 1. 会社機で既存値あり: --no-tty --promptDefaults でも現在値をそのまま維持する
    cfg.write_text('[data]\nwork = true\nno_sudo = false\nwork_pi_profile = "bedrock"\n', encoding="utf-8")
    data1 = run_init("--no-tty", "--promptDefaults")
    assert data1["work"] is True
    assert data1["no_sudo"] is False
    assert data1["work_pi_profile"] == "bedrock"
    assert "chezmoi init --prompt" in cfg.read_text(encoding="utf-8")

    # 2. --prompt --promptDefaults (Enter 連打相当): 現在値がデフォルトのためそのまま維持される
    data2 = run_init("--prompt", "--promptDefaults")
    assert data2["work_pi_profile"] == "bedrock"
    assert data2["no_sudo"] is False

    # 3. --prompt --promptChoice で会社機の work_pi_profile を copilot に切替できる
    data3 = run_init("--prompt", "--promptDefaults", "--promptChoice", "Pi provider profile (work_pi_profile)=copilot")
    assert data3["work_pi_profile"] == "copilot"

    # 4. Linux 上では --prompt --promptBool で no_sudo も切替できる
    if sys.platform.startswith("linux"):
        data_linux = run_init(
            "--prompt",
            "--promptDefaults",
            "--promptBool",
            "Skip sudo scripts (no_sudo) [shared: y / dedicated: n]=true",
        )
        assert data_linux["no_sudo"] is True

    # 5. 不正な型の既存値が入っていても非対話 init で EOF クラッシュしない
    cfg.write_text('[data]\nwork = true\nno_sudo = "bad"\nwork_pi_profile = "unknown"\n', encoding="utf-8")
    data4 = run_init("--no-tty", "--promptDefaults")
    assert data4["work"] is True

    # 6. Linux 会社機コンテキストで execute-template --init が構文・既存値維持を通過する
    linux_ctx = json.dumps(
        json.dumps(
            {
                "chezmoi": {
                    "os": "linux",
                    "homeDir": "/home/worker",
                    "sourceDir": "/repo/home",
                    "username": "worker",
                },
                "work": True,
                "no_sudo": True,
                "work_pi_profile": "bedrock",
            }
        )
    )
    tmpl = f"{{{{ with {linux_ctx} | fromJson }}}}{CONFIG_TEMPLATE.read_text(encoding='utf-8')}{{{{ end }}}}"
    empty_cfg = tmp_path / "empty.toml"
    empty_cfg.write_text("", encoding="utf-8")
    res = subprocess.run(
        [chezmoi, "--source", str(ROOT), "--config", str(empty_cfg), "execute-template", "--init"],
        input=tmpl,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert res.returncode == 0, res.stderr
    parsed_linux = tomllib.loads(res.stdout)["data"]
    assert parsed_linux["no_sudo"] is True
    assert parsed_linux["work_pi_profile"] == "bedrock"

    # 7. 自宅機 (work=false) では prompt が発火せず既存データのみ維持する
    cfg.write_text("[data]\nwork = false\n", encoding="utf-8")
    data_home = run_init("--prompt", "--no-tty")
    assert data_home["work"] is False
    assert "no_sudo" not in data_home
    assert "work_pi_profile" not in data_home
    assert "pushguard_allow" not in data_home


PUSHGUARD_PROMPT = (
    "Allowed push targets (pushguard_allow) "
    "[GitHub org or host/owner; separate several with spaces; empty: ask again next time]"
)


def test_config_work_init_asks_pushguard_allow_once(tmp_path, monkeypatch):
    """会社機の chezmoi init は pushguard_allow を 1 問だけ尋ね、答えを [data] に保存する。非対話では尋ねず、空欄は保存しない。"""
    monkeypatch.delenv("no_proxy", raising=False)
    chezmoi = chezmoi_bin()
    dest = tmp_path / "dest"
    dest.mkdir()
    cfg = tmp_path / "chezmoi.toml"
    state = tmp_path / "state.boltdb"

    def run_init(*extra_args: str, tty: bool = False, defaults: bool = True) -> dict:
        """tty=True は、疑似端末を stdin にして、尋ねられる状況（stdinIsATTY）を作る。答えは --promptString で与える。

        defaults=False は --promptDefaults を付けない（質問の条件 stdinIsATTY だけで、尋ねないことを確かめる）。
        """
        master = slave = None
        if tty:
            import pty

            master, slave = pty.openpty()
        try:
            res = subprocess.run(
                [chezmoi, "--source", str(ROOT), "--destination", str(dest), "--config", str(cfg),
                 "--persistent-state", str(state), "init", "--force", *(["--promptDefaults"] if defaults else []), *extra_args],
                stdin=slave if tty else subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
                timeout=30,  # 尋ねる状況で答えが無いと、入力待ちで止まる（止まったら失敗にする）
            )
        finally:
            for fd in (master, slave):
                if fd is not None:
                    os.close(fd)
        assert res.returncode == 0, res.stderr
        return tomllib.loads(cfg.read_text(encoding="utf-8"))["data"]

    # 1. 非対話の初回（safe-update など）は尋ねず、保存もしない（このとき push はすべて拒否される）
    cfg.write_text("[data]\nwork = true\n", encoding="utf-8")
    assert "pushguard_allow" not in run_init("--no-tty")
    # 1b. --promptDefaults も無い非対話でも、質問の条件（stdinIsATTY）が尋ねさせず、入力待ち・EOF で落ちない
    assert "pushguard_allow" not in run_init("--no-tty", defaults=False)

    # 2〜4 は疑似端末が要る（POSIX のみ。Windows は分岐で飛ばす）
    if os.name == "posix":
        # 2a. 端末から safe-update 相当（--no-tty）や既定のまま（--promptDefaults）で呼んでも、入力待ちで止まらず、保存もしない
        assert "pushguard_allow" not in run_init("--no-tty", tty=True)
        assert "pushguard_allow" not in run_init(tty=True)
        # 2b. 型違いの既存値があっても、止まらず、捨てる
        cfg.write_text("[data]\nwork = true\npushguard_allow = 5\n", encoding="utf-8")
        assert "pushguard_allow" not in run_init(tty=True)
        # 2c. 端末で初めて init すると尋ねられ、答えが保存される
        cfg.write_text("[data]\nwork = true\n", encoding="utf-8")
        data = run_init(f"--promptString={PUSHGUARD_PROMPT}=Acme", tty=True)
        assert data["pushguard_allow"] == "Acme"
        # 3. 保存後は、尋ねずに維持する（非対話でも消えない）
        assert run_init("--no-tty")["pushguard_allow"] == "Acme"
        assert run_init("--no-tty", tty=True)["pushguard_allow"] == "Acme"
        # 4. --prompt の Enter 連打（--promptDefaults）は現在値を維持し、答えれば直せる。
        #    空欄は保存せず、キーごと消える（次の対話 init でまた尋ねる）
        assert run_init("--prompt", tty=True)["pushguard_allow"] == "Acme"
        assert run_init("--prompt", f"--promptString={PUSHGUARD_PROMPT}=acme-two", tty=True)["pushguard_allow"] == "acme-two"
        assert "pushguard_allow" not in run_init("--prompt", f"--promptString={PUSHGUARD_PROMPT}=", tty=True)

    # 5. 自宅機は、端末でも尋ねない
    cfg.write_text("[data]\nwork = false\n", encoding="utf-8")
    if os.name == "posix":
        assert "pushguard_allow" not in run_init("--prompt", tty=True)


# ─── 自宅 Gitea 用 tachy 認証（~/.config/ai-pr/、Bitwarden 初回展開） ────


@pytest.mark.parametrize("os_name", ["linux", "darwin", "windows"])
@pytest.mark.parametrize(
    ("username", "data"),
    [
        ("applejxd", {"work": True}),
        ("other", None),
        (r"CORP\worker", None),
    ],
)
def test_ai_pr_is_excluded_on_work_and_non_personal(tmp_path, os_name, username, data):
    """会社 PC (.work=true) や非個人ユーザでは BW_SESSION があっても ~/.config/ai-pr/ を一切展開しない。"""
    rendered = render(
        home=str(tmp_path),
        os_name=os_name,
        username=username,
        bw_session="dummy-session",
        data=data,
    )
    assert ".config/ai-pr/" in rendered
    assert ".config/ai-pr/**" in rendered
    assert ".config/ai-pr/profiles.json" in rendered
    assert ".config/ai-pr/gitea-bot.token" in rendered
    assert "!.config/ai-pr/" not in rendered
    assert "!.config/ai-pr/**" not in rendered


def test_ai_pr_is_deployed_once_on_windows_and_preserves_existing_files(tmp_path):
    """Windows の個人 PC では .config/ai-pr/ ディレクトリだけ戻し、未展開ファイルのみ初回展開する。"""
    rendered = render(home=str(tmp_path), os_name="windows", bw_session="session")
    assert "!.config/ai-pr/" in rendered
    assert "!.config/ai-pr/**" not in rendered
    assert ".config/ai-pr/profiles.json" not in rendered
    assert ".config/ai-pr/gitea-bot.token" not in rendered

    # BW_SESSION が無い間は両方とも除外される
    no_sess = render(home=str(tmp_path), os_name="windows")
    assert ".config/ai-pr/profiles.json" in no_sess
    assert ".config/ai-pr/gitea-bot.token" in no_sess

    # 片方だけ既存ファイルがあれば、既存側だけ保護して未展開側は残す
    d = tmp_path / ".config" / "ai-pr"
    d.mkdir(parents=True)
    (d / "profiles.json").write_text("{}", encoding="utf-8")
    partial = render(home=str(tmp_path), os_name="windows", bw_session="session")
    assert ".config/ai-pr/profiles.json" in partial
    assert ".config/ai-pr/gitea-bot.token" not in partial

    # 両方展開済みならセッションがあっても再描画しない
    (d / "gitea-bot.token").write_text("tok\n", encoding="utf-8")
    after = render(home=str(tmp_path), os_name="windows", bw_session="session")
    assert ".config/ai-pr/profiles.json" in after
    assert ".config/ai-pr/gitea-bot.token" in after


def _make_stub_bw(bin_dir: Path) -> Path:
    """Bitwarden CLI (`bw`) のクロスプラットフォーム・スタブを bin_dir へ作成する。"""
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub_py = bin_dir / "_stub_bw.py"
    stub_py.write_text(
        """import os
import sys

args = sys.argv[1:]
if os.environ.get("STUB_BW_FORBID") == "1":
    sys.stderr.write("bw must not be called\\n")
    sys.exit(99)
if args[:3] == ["get", "item", "ai-pr-gitea-home"]:
    sys.stdout.write(os.environ["STUB_BW_ITEM_JSON"])
    sys.exit(0)
if args[:1] == ["--version"]:
    sys.stdout.write("2026.9.1\\n")
    sys.exit(0)
sys.stderr.write(f"unexpected bw args: {args!r}\\n")
sys.exit(2)
""",
        encoding="utf-8",
    )
    unix_bw = bin_dir / "bw"
    unix_bw.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{stub_py}" "$@"\n', encoding="utf-8")
    unix_bw.chmod(unix_bw.stat().st_mode | stat.S_IXUSR)

    win_bw = bin_dir / "bw.cmd"
    win_bw.write_text(f'@"{sys.executable}" "{stub_py}" %*\r\n', encoding="utf-8")
    return bin_dir


def _render_ai_pr_template(
    template_path: Path,
    *,
    home_dir: str,
    cfg_path: Path,
    path_env: str,
    item_json: dict | None = None,
    username: str = "applejxd",
    os_name: str = "linux",
    data: dict | None = None,
    forbid_bw: bool = False,
) -> str:
    context = {
        "chezmoi": {
            "os": os_name,
            "username": username,
            "homeDir": home_dir,
        },
        **(data or {}),
    }
    env = dict(os.environ)
    env["PATH"] = path_env
    env["BW_SESSION"] = "dummy-session"
    if item_json is not None:
        env["STUB_BW_ITEM_JSON"] = json.dumps(item_json)
    if forbid_bw:
        env["STUB_BW_FORBID"] = "1"
    else:
        env.pop("STUB_BW_FORBID", None)
    result = subprocess.run(
        [
            chezmoi_bin(),
            "--source",
            str(ROOT),
            "--config",
            str(cfg_path),
            "execute-template",
            "--override-data",
            json.dumps(context),
        ],
        input=template_path.read_text(encoding="utf-8"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_ai_pr_bitwarden_templates_render_and_match_ai_pr_cli(tmp_path):
    """Bitwarden Secure Note `ai-pr-gitea-home` から profiles.json と gitea-bot.token が正しく展開され ai_pr_cli で読める。"""
    bin_dir = _make_stub_bw(tmp_path / "stub-bin")
    path_with_bw = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
    empty_cfg = tmp_path / "empty.toml"
    empty_cfg.write_text("", encoding="utf-8")
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    # 1. 全フィールド指定（host・username・scheme=https・前後空白改行付きトークン）
    sample_pat = "test-token-value"
    item_full = {
        "name": "ai-pr-gitea-home",
        "type": 2,
        "notes": f"  \n  {sample_pat}  \r\n ",
        "fields": [
            {"name": "host", "value": "gitea.example.local:3000", "type": 0},
            {"name": "username", "value": "custom-bot", "type": 0},
            {"name": "scheme", "value": "https", "type": 0},
        ],
    }
    token_out = _render_ai_pr_template(
        AI_PR_TOKEN_TEMPLATE,
        home_dir=str(fake_home),
        cfg_path=empty_cfg,
        path_env=path_with_bw,
        item_json=item_full,
    )
    assert token_out == f"{sample_pat}\n"

    profiles_out = _render_ai_pr_template(
        AI_PR_PROFILES_TEMPLATE,
        home_dir=str(fake_home),
        cfg_path=empty_cfg,
        path_env=path_with_bw,
        item_json=item_full,
    )
    assert profiles_out.endswith("\n")
    parsed = json.loads(profiles_out)
    expected_token_path = str(fake_home / ".config" / "ai-pr" / "gitea-bot.token")
    expected_entry = {
        "base_url": "https://gitea.example.local:3000",
        "bot_user": "custom-bot",
        "token_file": expected_token_path,
    }
    assert parsed == {
        "gitea": expected_entry,
        "hosts": {"gitea.example.local:3000": expected_entry},
    }

    # ai_pr_cli.py の resolve_platform_profile / apply_profile_base_url / mint_auth がそのまま読めること
    token_file = fake_home / ".config" / "ai-pr" / "gitea-bot.token"
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text(token_out, encoding="utf-8")

    cli_path = ROOT / "home" / "dot_agents" / "skills" / "ai-pr-pipeline" / "scripts" / "ai_pr_cli.py"
    spec = importlib.util.spec_from_file_location("ai_pr_cli_tmpl_check", cli_path)
    assert spec is not None and spec.loader is not None
    cli_mod = importlib.util.module_from_spec(spec)
    sys.modules["ai_pr_cli_tmpl_check"] = cli_mod
    try:
        spec.loader.exec_module(cli_mod)

        target = cli_mod.RepoTarget(
            platform="gitea",
            host="gitea.example.local:3000",
            scheme="http",
            owner="owner",
            repo="demo",
            base_branch="develop",
            remote_url="http://gitea.example.local:3000/owner/demo.git",
        )
        resolved_profile = cli_mod.resolve_platform_profile(target, parsed)
        resolved_target = cli_mod.apply_profile_base_url(target, resolved_profile)
        assert resolved_target.scheme == "https"
        assert resolved_target.host == "gitea.example.local:3000"
        git_user, secret_tok, auth_header = cli_mod.mint_auth(resolved_target, resolved_profile)
        assert git_user == "custom-bot"
        assert secret_tok == sample_pat
        assert auth_header == f"token {sample_pat}"
    finally:
        sys.modules.pop("ai_pr_cli_tmpl_check", None)

    # 2. username・scheme 省略時の既定値（ai-bot / http）と大文字ホスト・末尾スラッシュの正規化
    item_defaults = {
        "name": "ai-pr-gitea-home",
        "type": 2,
        "notes": "tok-default",
        "fields": [{"name": "host", "value": " Gitea.Home.Lan:3000/ ", "type": 0}],
    }
    parsed_defaults = json.loads(
        _render_ai_pr_template(
            AI_PR_PROFILES_TEMPLATE,
            home_dir=str(fake_home),
            cfg_path=empty_cfg,
            path_env=path_with_bw,
            item_json=item_defaults,
        )
    )
    assert parsed_defaults["gitea"]["bot_user"] == "ai-bot"
    assert parsed_defaults["gitea"]["base_url"] == "http://gitea.home.lan:3000"
    assert "gitea.home.lan:3000" in parsed_defaults["hosts"]

    # 3. scheme 未指定でも host に https:// が含まれていれば scheme を保持する
    item_host_with_scheme = {
        "name": "ai-pr-gitea-home",
        "type": 2,
        "notes": "tok-tls",
        "fields": [{"name": "host", "value": "https://gitea.tls.lan:8443/", "type": 0}],
    }
    parsed_tls = json.loads(
        _render_ai_pr_template(
            AI_PR_PROFILES_TEMPLATE,
            home_dir=str(fake_home),
            cfg_path=empty_cfg,
            path_env=path_with_bw,
            item_json=item_host_with_scheme,
        )
    )
    assert parsed_tls["gitea"]["base_url"] == "https://gitea.tls.lan:8443"
    assert "gitea.tls.lan:8443" in parsed_tls["hosts"]

    # 4. 欠落時耐性: fields が空/未設定・notes が空白のみ/null/未設定でもクラッシュせず安全に描画する
    for item_empty in (
        {"name": "ai-pr-gitea-home", "type": 2, "notes": "   \n  ", "fields": []},
        {"name": "ai-pr-gitea-home", "type": 2, "notes": None, "fields": None},
        {"name": "ai-pr-gitea-home", "type": 2},
    ):
        assert (
            _render_ai_pr_template(
                AI_PR_TOKEN_TEMPLATE,
                home_dir=str(fake_home),
                cfg_path=empty_cfg,
                path_env=path_with_bw,
                item_json=item_empty,
            )
            == ""
        )
        parsed_empty = json.loads(
            _render_ai_pr_template(
                AI_PR_PROFILES_TEMPLATE,
                home_dir=str(fake_home),
                cfg_path=empty_cfg,
                path_env=path_with_bw,
                item_json=item_empty,
            )
        )
        assert parsed_empty == {
            "gitea": {"bot_user": "ai-bot", "token_file": expected_token_path},
        }

    # 5. work=True・非個人ユーザ・bw 不在時は Bitwarden を一切呼ばず空出力になる
    for tmpl in (AI_PR_TOKEN_TEMPLATE, AI_PR_PROFILES_TEMPLATE):
        assert (
            _render_ai_pr_template(
                tmpl,
                home_dir=str(fake_home),
                cfg_path=empty_cfg,
                path_env=path_with_bw,
                data={"work": True},
                forbid_bw=True,
            )
            == ""
        )
        assert (
            _render_ai_pr_template(
                tmpl,
                home_dir=str(fake_home),
                cfg_path=empty_cfg,
                path_env=path_with_bw,
                username="worker",
                forbid_bw=True,
            )
            == ""
        )
        no_bw_dir = tmp_path / "no-bw"
        no_bw_dir.mkdir(exist_ok=True)
        assert (
            _render_ai_pr_template(
                tmpl,
                home_dir=str(fake_home),
                cfg_path=empty_cfg,
                path_env=str(no_bw_dir),
                forbid_bw=True,
            )
            == ""
        )
