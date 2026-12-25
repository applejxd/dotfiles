"""home/dot_local/bin/executable_pi-sandbox-runner・executable_pib・executable_pib-shell: pi のコマンド実行を包む囲い。

設定 (runner.toml・runner.local.toml) の検証、bwrap の引数の組み立て (純粋な部分)、CLI の fail-closed、
実際の bwrap での効き目 (bwrap が使える環境だけ)、pib と pib-shell の起動を確かめる。
実機の GPU・docker・実際の pi での確認は scripts/pi_sandbox_selftest.py (docs/spec/sandbox/pi-sandbox-runner.md)。
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import itertools
import json
import os
import posixpath
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "home" / "dot_local" / "bin" / "executable_pi-sandbox-runner"
PIB = ROOT / "home" / "dot_local" / "bin" / "executable_pib"
PIB_SHELL = ROOT / "home" / "dot_local" / "bin" / "executable_pib-shell"
SHIPPED_CONFIG = ROOT / "home" / "dot_config" / "pi-sandbox" / "runner.toml"
LOCAL_EXAMPLE = ROOT / "home" / "dot_config" / "pi-sandbox" / "runner.local.toml.example"
SPEC = ROOT / "docs" / "spec" / "sandbox" / "pi-sandbox-runner.md"


def _load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


runner = _load("pi_sandbox_runner_under_test", RUNNER)
pib = _load("pib_under_test", PIB)

MINIMAL = "version = 1\n"

# runner は bwrap と os.getuid() を使う Linux 専用。設定の検証と引数の組み立て (純粋な部分) だけは、どの OS でも回す
linux_only = pytest.mark.skipif(
    sys.platform != "linux", reason="runner は Linux 専用 (bwrap・getuid)"
)


class FakeHost:
    """ファイルシステムを、与えた集合で置き換える。dirs / socks / files の和が「存在するもの」。"""

    def __init__(
        self, *, dirs=(), files=(), socks=(), links=None, texts=None, uid=1000, home="/home/u"
    ):
        self.dirs, self.files, self.socks = set(dirs), set(files), set(socks)
        self.links = dict(links or {})
        self.texts = dict(texts or {})
        self.uid, self.home = uid, home

    def exists(self, p: str) -> bool:
        return p in self.dirs or p in self.files or p in self.socks

    def isdir(self, p: str) -> bool:
        return p in self.dirs

    def issock(self, p: str) -> bool:
        return p in self.socks

    def realpath(self, p: str) -> str:
        p = posixpath.normpath(p)  # 実際の realpath と同じく、末尾の / などを整える
        return self.links.get(p, p)

    def islink(self, p: str) -> bool:
        return p in self.links and self.links[p] != p

    def glob(self, pattern: str) -> list[str]:
        prefix = pattern.split("[")[0]
        return sorted(p for p in self.files if p.startswith(prefix) and p[len(prefix) :].isdigit())

    def read_text(self, p: str) -> str:
        return self.texts.get(p, "")

    def listdir(self, p: str) -> list[str]:
        base = p.rstrip("/")
        prefix = "/" if not base else f"{base}/"
        names: set[str] = set()
        for item in self.dirs | self.files | self.socks | set(self.links):
            if item.startswith(prefix):
                rest = item[len(prefix) :]
                if rest and "/" not in rest:
                    names.add(rest)
        return sorted(names)

    def host(self):
        return runner.Host(
            home=self.home,
            uid=self.uid,
            exists=self.exists,
            isdir=self.isdir,
            issock=self.issock,
            realpath=self.realpath,
            islink=self.islink,
            glob=self.glob,
            read_text=self.read_text,
            listdir=self.listdir,
        )


def config(text: str = MINIMAL):
    return runner.parse_config(text)


# --- 設定の検証 ---------------------------------------------------------------


def test_minimal_config_has_safe_defaults():
    cfg = config()
    assert cfg.gpu_devices == ()
    assert cfg.hide_dirs == () and cfg.hide_files == ()
    assert cfg.visible_read == () and cfg.visible_write == () and cfg.env_unset == ()
    assert cfg.docker_block is True and cfg.git_protect is True


def test_shipped_config_is_valid_and_hides_credentials():
    cfg = runner.parse_config(SHIPPED_CONFIG.read_text(encoding="utf-8"))
    assert cfg.gpu_devices == ("auto",)
    assert cfg.docker_block and cfg.git_protect
    assert "~/.ssh" in cfg.hide_dirs and "~/.config/gh" in cfg.hide_dirs
    assert "~/.pi/agent/auth.json" in cfg.hide_files
    # store ヘルパーの認証 (git の push に使われる) は、ファイルが見える場所にあっても隠す
    assert "~/.git-credentials" in cfg.hide_files and "~/.config/git/credentials" in cfg.hide_files
    assert {"GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK"} <= set(cfg.env_unset)
    # このリポジトリが環境変数で扱う秘密 (Bitwarden のセッション・Hugging Face・検索の鍵・sops の鍵) も内側へ渡さない
    assert {
        "BW_SESSION",
        "BW_CLIENTID",
        "BW_CLIENTSECRET",
        "BW_PASSWORD",
        "HF_TOKEN",
        "HUGGING_FACE_HUB_TOKEN",
        "BRAVE_API_KEY",
        "EXA_API_KEY",
        "TAVILY_API_KEY",
        "OPENALEX_API_KEY",
        "SEMANTICSCHOLAR_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "SOPS_AGE_KEY",
        "AWS_BEARER_TOKEN_BEDROCK",
    } <= set(cfg.env_unset)
    # 名前の型でも消す (将来の新しい名前も拾う)。T3 Code の MCP のトークンは、型と名前の両方に入れてある
    assert {"*_TOKEN", "*_KEY", "*_SECRET", "*PASSWORD*", "BW_*"} <= set(cfg.env_unset_patterns)
    assert "T3_MCP_BEARER_TOKEN" in cfg.env_unset
    # age 秘密鍵・Bitwarden CLI のデータ・シェルの履歴 (直接打った秘密が残りうる) も隠す
    assert {"~/.config/sops/age", "~/.config/Bitwarden CLI"} <= set(cfg.hide_dirs)
    assert {"~/.zsh_history", "~/.bash_history"} <= set(cfg.hide_files)


@pytest.fixture(autouse=True)
def _pib_system_locations(monkeypatch, tmp_path):
    """pib の検査は、システムの Python と bwrap の場所 (/usr/bin/...) を見る。

    Linux 以外・bwrap の無い試験機でも他の検査を確かめられるよう、実在する Python と、make_setup が置く偽の bwrap に差し替える。
    """
    monkeypatch.setattr(pib, "SYSTEM_PYTHON", sys.executable)
    monkeypatch.setattr(pib, "BWRAP_PATHS", (str(tmp_path / "fakebin" / "bwrap"),))


POLICY = ROOT / "home" / ".chezmoitemplates" / "pi-permission-policy.json"


def _policy_permission() -> dict:
    return json.loads(POLICY.read_text(encoding="utf-8"))["permission"]


def _action(rule) -> str:
    return rule if isinstance(rule, str) else rule["action"]


def test_hide_and_the_path_deny_of_the_file_tools_are_the_same_set():
    """囲いの hide と、ファイルの道具 (read など。囲いの外で動く) の path 拒否は、同じ集合に保つ。

    囲いの中で隠しても、read ツールで読めれば意味がない (YOLO は ask を自動で許可するので、確認にも頼れない)。
    ~/ の固定パスの拒否のうち、``X`` と ``X/*`` の対はディレクトリ、``X`` だけはファイルとして、hide と照合する。
    食い違ったら、pi-permission-policy.json の path か runner.toml の hide のどちらかが漏れている。
    """
    cfg = runner.parse_config(SHIPPED_CONFIG.read_text(encoding="utf-8"))
    rules = _policy_permission()["path"]
    denied = {
        k for k, v in rules.items() if _action(v) == "deny" and k.startswith("~/") and "*" not in k
    }
    dirs = {k for k in denied if rules.get(f"{k}/*") and _action(rules[f"{k}/*"]) == "deny"}
    assert set(cfg.hide_dirs) == dirs, set(cfg.hide_dirs) ^ dirs
    assert "~/.config/gitea-flow" in dirs  # v2 の既定 PAT 置き場は両方からの消し忘れも検出する。
    assert set(cfg.hide_files) == denied - dirs, set(cfg.hide_files) ^ (denied - dirs)


def _chezmoi_pi_targets():
    """chezmoi が ~/.pi/agent へ配るものの名前 (ソースの home/dot_pi/agent の項目を、配備先の名前へ直す)。(名前, ディレクトリか)"""
    found = []
    for item in sorted((ROOT / "home" / "dot_pi" / "agent").iterdir()):
        name = item.name.removeprefix("modify_").removeprefix("create_")
        for suffix in (".py.tmpl", ".tmpl"):
            name = name.removesuffix(suffix)
        found.append(
            (name.replace("dot_", ".", 1) if name.startswith("dot_") else name, item.is_dir())
        )
    return found


def test_path_write_denies_what_the_box_keeps_read_only_and_the_control_files():
    """囲いの中で読み取り専用に見せるもの (visible.read) と、囲い・pi の制御ファイルは、ファイルの道具でも書かせない。

    ファイルの道具は囲いの外で動く。これらはホストで後から実行・読み込まれる (runner 自身の実行環境、pi の拡張・
    ランチャー・設定、シェルの設定を含む)。囲いの中で読み取り専用にしているのは、書き換えられると囲いが外れるからである。
    読み取りは許す (調べるために読める)。許可リスト型 (~/.pi/agent/* を deny し、sessions だけ allow) にはしない:
    方向別の規則は共通の path の後に足されるので、後ろの allow が *.env の deny やリンク先の保護を上書きしてしまう。
    """
    cfg = runner.parse_config(SHIPPED_CONFIG.read_text(encoding="utf-8"))
    permission = _policy_permission()
    rules = permission["path_write"]
    assert all(_action(v) == "deny" and v.get("reason") for v in rules.values())  # allow を置かない
    deny = set(rules)
    for entry in cfg.visible_read:  # X と X/* の両方 (ファイルだと X/* は何にも当たらないだけ)
        assert entry in deny and f"{entry}/*" in deny, entry
    assert {"~/.config/pi-sandbox", "~/.config/pi-sandbox/*"} <= deny
    # pi の実行ファイル・拡張・package・設定: chezmoi が配るものと、pi が自分で作る場所 (bin・git・install・npm)
    # tmp は、-e で指定した一時 package (拡張のコード) の置き場
    for name in ("bin", "git", "install", "npm", "extensions", "agents", "prompts", "tmp"):
        assert f"~/.pi/agent/{name}" in deny and f"~/.pi/agent/{name}/*" in deny, name
    assert "~/.pi/agent/settings.json" in deny  # shellPath
    assert "~/.pi/agent/sessions/*" not in deny  # 子エージェントの成果物の置き場は書ける
    read_denied = {
        k for k, v in permission["path"].items() if _action(v) == "deny"
    }  # 読み取りも拒否のもの (models.json など) は path 側で守る
    for name, is_dir in _chezmoi_pi_targets():
        key = f"~/.pi/agent/{name}"
        if key in read_denied:
            continue
        assert key in deny, name
        if is_dir:
            assert f"{key}/*" in deny, name
    assert not (deny & read_denied)  # 読み取りの拒否 (path) とは別の面


def test_shipped_config_shows_only_the_wsl_resolv_conf_under_mnt():
    """WSL2 の /etc/resolv.conf は /mnt/wsl/resolv.conf へのリンク。/mnt を覆うと名前解決が壊れる。
    そのファイル 1 つだけを、読み取り専用で見せる。"""
    cfg = runner.parse_config(SHIPPED_CONFIG.read_text(encoding="utf-8"))
    assert "/mnt/wsl/resolv.conf" in cfg.visible_read
    assert "/mnt/wsl/resolv.conf" not in cfg.visible_write
    shown = [*cfg.visible_read, *cfg.visible_write]
    assert not any(p in ("/mnt", "/mnt/wsl", "/mnt/c") or p.startswith("/mnt/c/") for p in shown)


def test_shell_pre_binds_the_wsl_resolv_conf_after_masking_mnt():
    """/mnt を覆ったあとに、resolv.conf だけを重ねる (順序が逆だと消える)。WSL でない機 (ファイルが無い) では何もしない。"""
    cfg = runner.parse_config(SHIPPED_CONFIG.read_text(encoding="utf-8"))
    bind = ["--ro-bind", "/mnt/wsl/resolv.conf", "/mnt/wsl/resolv.conf"]
    pre, _ = runner.build_shell_pre(cfg, "/w/ws", shell_fake(files={"/mnt/wsl/resolv.conf"}).host())
    tmpfs_mnt = next(i for i, a in enumerate(pre) if a == "--tmpfs" and pre[i + 1] == "/mnt")
    at = next(i for i in range(len(pre)) if pre[i : i + 3] == bind)
    assert at > tmpfs_mnt
    plain, _ = runner.build_shell_pre(cfg, "/w/ws", shell_fake().host())
    assert "/mnt/wsl/resolv.conf" not in plain


def test_shipped_config_binds_ms_playwright_read_only_without_exposing_cache_root():
    """Playwright の導入済みブラウザ (~/.cache/ms-playwright) は読み取り専用で見せ、~/.cache 全体や write には開けない。"""
    cfg = runner.parse_config(SHIPPED_CONFIG.read_text(encoding="utf-8"))
    assert "~/.cache/ms-playwright" in cfg.visible_read
    assert "~/.cache/ms-playwright" not in cfg.visible_write
    assert "~/.cache" not in (*cfg.visible_read, *cfg.visible_write)

    pw = "/home/u/.cache/ms-playwright"
    bind = ["--ro-bind", pw, pw]
    pre, _ = runner.build_shell_pre(cfg, "/w/ws", shell_fake(dirs={pw}).host())
    tmpfs_home = next(i for i, a in enumerate(pre) if a == "--tmpfs" and pre[i + 1] == "/home/u")
    at = next(i for i in range(len(pre)) if pre[i : i + 3] == bind)
    assert at > tmpfs_home
    plain, _ = runner.build_shell_pre(cfg, "/w/ws", shell_fake().host())
    assert pw not in plain


def test_shipped_config_never_makes_the_whole_huggingface_cache_writable():
    """~/.cache/huggingface には認証 (token・stored_tokens) が同居する。モデルとデータセットの下だけを書き込み可にする。"""
    cfg = runner.parse_config(SHIPPED_CONFIG.read_text(encoding="utf-8"))
    shown = (*cfg.visible_read, *cfg.visible_write)
    assert "~/.cache/huggingface" not in shown and "~/.cache" not in shown
    assert "~/.cache/huggingface/hub" in cfg.visible_write
    # 利用者が上の親を見せても、認証は隠れる
    assert {"~/.cache/huggingface/token", "~/.cache/huggingface/stored_tokens"} <= set(
        cfg.hide_files
    )


def test_shipped_config_shows_git_settings_but_never_the_whole_git_directory():
    """~/.config/git を丸ごと見せると、store ヘルパーの認証 (credentials) も見える。設定のファイルだけを見せる。"""
    cfg = runner.parse_config(SHIPPED_CONFIG.read_text(encoding="utf-8"))
    shown = (*cfg.visible_read, *cfg.visible_write)
    assert "~/.config/git" not in shown
    assert {"~/.config/git/config", "~/.config/git/config.local", "~/.config/git/user"} <= set(
        cfg.visible_read
    )
    assert not any(p in ("~/.config", "~/.local", "~/.cache", "~/.pi") for p in shown)
    assert all(not p.startswith("~/.ssh") and not p.startswith("~/.config/gh") for p in shown)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "version"),
        ("version = 2\n", "version"),
        ('version = "1"\n', "version"),
        ("version = true\n", "version"),
        ("version = 1.0\n", "version"),
        ("version = 1\nextra_args = []\n", "未知のキー"),
        ("version = 1\n[gpu]\nextra = 1\n", "未知のキー"),
        ("version = 1\n[visible]\nextra = 1\n", "未知のキー"),
        ("version = 1\n[env]\nextra = 1\n", "未知のキー"),
        ("version = 1\n[env]\nunset_patterns = ['a-b']\n", "名前の文字と"),
        ("version = 1\n[env]\nunset_patterns = ['*']\n", "名前の文字を含まない"),
        ("version = 1\n[env]\nunset_patterns = ['??']\n", "名前の文字を含まない"),
        ("version = 1\n[env]\nunset_patterns = 'x'\n", "文字列の配列"),
        ("version = 1\n[hide]\ndirs = 'x'\n", "文字列の配列"),
        ("version = 1\n[hide]\ndirs = [1]\n", "文字列の配列"),
        ("version = 1\n[visible]\nread = 'x'\n", "文字列の配列"),
        ("version = 1\n[docker]\nblock = 'yes'\n", "true / false"),
        ("version = 1\n[git]\nprotect = 1\n", "true / false"),
        ("version = 1\ngpu = 3\n", "表にする"),
        ("version = 1\n[gpu]\ndevices = ['/etc/passwd']\n", "gpu.devices"),
        ("version = 1\n[gpu]\ndevices = ['/dev/../etc/passwd']\n", "gpu.devices"),
        ("version = 1\n[gpu]\ndevices = ['nvidia0']\n", "gpu.devices"),
        ("version = 1\n[gpu]\ndevices = ['/dev/']\n", "gpu.devices"),
        ("version = 1\n[gpu]\ndevices = ['/dev']\n", "gpu.devices"),
        ("version = 1\n[gpu]\ndevices = ['/dev//nvidia0']\n", "gpu.devices"),
        ("version = 1\n[gpu]\ndevices = ['/dev/dri/']\n", "gpu.devices"),
        ("version = 1\n[hide]\nfiles = ['relative/path']\n", "hide.files のパス"),
        ("version = 1\n[hide]\ndirs = ['/']\n", "hide.dirs のパス"),
        ("version = 1\n[hide]\ndirs = ['~/']\n", "hide.dirs のパス"),
        ("version = 1\n[visible]\nread = ['/']\n", "visible.read のパス"),
        ("version = 1\n[visible]\nwrite = ['~/']\n", "visible.write のパス"),
        ("version = 1\n[visible]\nread = ['relative']\n", "visible.read のパス"),
        ("version = 1\n[visible]\nread = ['~/a/../b']\n", r"\.\. は書けない"),
        ("version = 1\n[visible]\nwrite = ['/mnt/d/../c']\n", r"\.\. は書けない"),
        ("version = 1\n[hide]\nfiles = ['~/../x']\n", r"\.\. は書けない"),
        ("version = 1\n[env]\nunset = ['A B']\n", "環境変数の名前"),
        ("version = 1\n[env]\nunset = ['1ABC']\n", "環境変数の名前"),
        ("version = 1\n[env]\nunset = ['A=B']\n", "環境変数の名前"),
        ("version = [\n", "TOML"),
    ],
)
def test_invalid_config_is_rejected(text, message):
    with pytest.raises(runner.RunnerError, match=message):
        config(text)


def test_explicit_device_under_dev_is_accepted():
    cfg = config('version = 1\n[gpu]\ndevices = ["/dev/dri/renderD128", "auto"]\n')
    assert cfg.gpu_devices == ("/dev/dri/renderD128", "auto")


# --- コマンドラインの分割 -----------------------------------------------------


def test_parse_cli_takes_dash_c_and_optional_offline():
    assert runner.parse_cli(["-c", "echo hi"]) == (False, "echo hi")
    assert runner.parse_cli(["--offline", "-c", "echo hi"]) == (True, "echo hi")


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["-c"],
        ["-c", "  "],
        ["echo", "hi"],  # pi は -c でしか呼ばない。bash の他の使い方は受け付けない
        ["-i"],
        ["-c", "echo", "extra"],
        ["--offline"],
        ["-c", "x", "--offline"],
    ],
)
def test_parse_cli_rejects_everything_else(argv):
    with pytest.raises(runner.RunnerError):
        runner.parse_cli(argv)


# --- bwrap の引数の組み立て (GPU・隠蔽・docker・git) --------------------------


def test_gpu_auto_binds_only_existing_devices_with_dev_bind():
    fake = FakeHost(
        files={"/dev/dxg", "/dev/nvidiactl", "/dev/nvidia0", "/dev/nvidia1", "/dev/null"}
    )
    extra = runner.build_extra(config('version = 1\n[gpu]\ndevices = ["auto"]\n'), [], fake.host())
    assert extra == [
        "--dev-bind", "/dev/dxg", "/dev/dxg",
        "--dev-bind", "/dev/nvidiactl", "/dev/nvidiactl",
        "--dev-bind", "/dev/nvidia0", "/dev/nvidia0",
        "--dev-bind", "/dev/nvidia1", "/dev/nvidia1",
    ]  # fmt: skip


def test_gpu_off_and_missing_devices_add_nothing():
    fake = FakeHost(files={"/dev/dxg"})
    assert runner.build_extra(config(), [], fake.host()) == []
    cfg = config('version = 1\n[gpu]\ndevices = ["/dev/dri/renderD128"]\n')
    assert runner.build_extra(cfg, [], fake.host()) == []


def test_hide_covers_only_existing_paths_by_kind():
    fake = FakeHost(
        dirs={"/home/u/.ssh", "/home/u/.config/gh"},
        files={"/home/u/.netrc", "/home/u/.pi/agent/auth.json"},
    )
    cfg = config(
        """
        version = 1
        [hide]
        dirs = ["~/.ssh", "~/.aws", "~/.netrc"]
        files = ["~/.netrc", "~/.pi/agent/auth.json", "~/.vault-token", "~/.config/gh"]
        """
    )
    extra = runner.build_extra(cfg, [], fake.host())
    assert extra == [
        "--tmpfs", "/home/u/.ssh",  # 存在するディレクトリ
        "--ro-bind", "/dev/null", "/home/u/.netrc",  # ファイルは /dev/null で覆う
        "--ro-bind", "/dev/null", "/home/u/.pi/agent/auth.json",
    ]  # fmt: skip
    # dirs に書いた「ファイル」(~/.netrc) と、files に書いた「ディレクトリ」(~/.config/gh) は覆わない


def test_docker_block_hides_run_dir_and_sockets_once_per_target():
    fake = FakeHost(
        dirs={"/run/user/1000"},
        socks={"/run/docker.sock", "/var/run/docker.sock"},
        links={"/var/run/docker.sock": "/run/docker.sock"},
    )
    extra = runner.build_extra(config(), [], fake.host())
    assert extra == [
        "--tmpfs", "/run/user/1000",
        "--ro-bind", "/dev/null", "/run/docker.sock",
    ]  # fmt: skip


def test_docker_block_can_be_turned_off():
    fake = FakeHost(dirs={"/run/user/1000"}, socks={"/run/docker.sock"})
    cfg = config("version = 1\n[docker]\nblock = false\n")
    assert runner.build_extra(cfg, [], fake.host()) == []


def test_git_protect_makes_hooks_and_config_read_only_for_writable_git_dirs():
    wt = "/w/wt"
    common = "/w/main/.git"
    fake = FakeHost(
        dirs={wt, common, f"{common}/hooks", f"{common}/objects", "/tmp"},
        files={
            f"{common}/HEAD",
            f"{common}/config",
            f"{wt}/.git",  # worktree の .git はファイル (hooks / config を持たない)
            "/tmp/config",  # git ディレクトリではない場所の config には触らない
        },
    )
    pre = [
        "--ro-bind",
        "/",
        "/",
        "--bind",
        "/tmp",
        "/tmp",
        "--bind",
        wt,
        wt,
        "--bind",
        common,
        common,
    ]
    extra = runner.build_extra(config(), pre, fake.host())
    assert extra == [
        "--ro-bind", f"{common}/hooks", f"{common}/hooks",
        "--ro-bind", f"{common}/config", f"{common}/config",
    ]  # fmt: skip


def test_git_protect_covers_dot_git_directory_of_the_workspace():
    ws = "/w/repo"
    fake = FakeHost(
        dirs={ws, f"{ws}/.git", f"{ws}/.git/hooks", f"{ws}/.git/objects"},
        files={f"{ws}/.git/HEAD", f"{ws}/.git/config", f"{ws}/.git/config.worktree"},
    )
    extra = runner.build_extra(config(), ["--bind", ws, ws], fake.host())
    assert extra == [
        "--ro-bind", f"{ws}/.git/hooks", f"{ws}/.git/hooks",
        "--ro-bind", f"{ws}/.git/config", f"{ws}/.git/config",
        "--ro-bind", f"{ws}/.git/config.worktree", f"{ws}/.git/config.worktree",
    ]  # fmt: skip


def test_git_protect_ignores_binds_to_a_different_target_and_can_be_off():
    ws = "/w/repo"
    fake = FakeHost(dirs={ws, f"{ws}/hooks", f"{ws}/objects"}, files={f"{ws}/HEAD", f"{ws}/config"})
    assert runner.build_extra(config(), ["--bind", ws, "/elsewhere"], fake.host()) == []
    off = config("version = 1\n[git]\nprotect = false\n")
    assert runner.build_extra(off, ["--bind", ws, ws], fake.host()) == []


def test_extra_order_is_gpu_git_hide_docker():
    fake = FakeHost(
        dirs={"/home/u/.ssh", "/run/user/1000", "/w/ws", "/w/ws/hooks", "/w/ws/objects"},
        files={"/dev/dxg", "/w/ws/HEAD", "/w/ws/config"},
    )
    cfg = config('version = 1\n[gpu]\ndevices = ["auto"]\n[hide]\ndirs = ["~/.ssh"]\n')
    extra = runner.build_extra(cfg, ["--bind", "/w/ws", "/w/ws"], fake.host())
    kinds = [a for a in extra if a.startswith("--")]
    assert kinds == ["--dev-bind", "--ro-bind", "--ro-bind", "--tmpfs", "--tmpfs"]
    # 順に: GPU → git (hooks と config) → 隠蔽 (~/.ssh) → docker (/run/user)


def test_hide_comes_after_git_protection_so_a_hidden_git_dir_stays_hidden():
    """隠す場所の中に git の bind があっても、後から重ねる隠蔽が勝つ (git の bind が再び見せない)。"""
    ws = "/w/ws"
    fake = FakeHost(
        dirs={ws, f"{ws}/.git", f"{ws}/.git/hooks", f"{ws}/.git/objects"},
        files={f"{ws}/.git/HEAD", f"{ws}/.git/config"},
    )
    cfg = config(f'version = 1\n[hide]\ndirs = ["{ws}/.git"]\n')
    extra = runner.build_extra(cfg, ["--bind", ws, ws], fake.host())
    assert extra[-2:] == ["--tmpfs", f"{ws}/.git"]
    assert extra.index("--tmpfs") > max(i for i, a in enumerate(extra) if a == "--ro-bind")


def test_git_protect_only_covers_targets_that_exist():
    """限界 (docs): 無い hooks・config.worktree は覆えない。内側から新規作成できる。"""
    ws = "/w/ws"
    fake = FakeHost(dirs={ws, f"{ws}/objects"}, files={f"{ws}/HEAD", f"{ws}/config"})
    extra = runner.build_extra(config(), ["--bind", ws, ws], fake.host())
    assert extra == ["--ro-bind", f"{ws}/config", f"{ws}/config"]


def test_hide_uses_the_resolved_path_of_symlinks():
    """リンクのままだと bwrap が失敗する。実体のパスで覆う。"""
    fake = FakeHost(
        dirs={"/data/ssh"},
        files={"/data/netrc"},
        links={"/home/u/.ssh": "/data/ssh", "/home/u/.netrc": "/data/netrc"},
    )
    cfg = config('version = 1\n[hide]\ndirs = ["~/.ssh"]\nfiles = ["~/.netrc"]\n')
    extra = runner.build_extra(cfg, [], fake.host())
    assert extra == ["--tmpfs", "/data/ssh", "--ro-bind", "/dev/null", "/data/netrc"]


# --- シェルモードの土台 (許可リスト型) -----------------------------------------

BASE = [
    "--die-with-parent", "--new-session", "--unshare-pid",
    "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
]  # fmt: skip


def shell_fake(**kw):
    dirs = {
        "/tmp",
        "/var/tmp",
        "/mnt",
        "/media",
        "/run/user",
        "/home/u",
        "/w/ws",
        *kw.pop("dirs", ()),
    }
    return FakeHost(dirs=dirs, **kw)


def test_shell_pre_starts_with_the_fixed_base_then_masks_then_home():
    pre, notes = runner.build_shell_pre(config(), "/w/ws", shell_fake().host())
    assert pre[: len(BASE)] == BASE
    assert pre[len(BASE) :] == [
        "--tmpfs", "/tmp", "--tmpfs", "/var/tmp", "--tmpfs", "/mnt", "--tmpfs", "/media",
        "--tmpfs", "/run/user", "--tmpfs", "/home/u",
        "--bind", "/w/ws", "/w/ws", "--chdir", "/w/ws",
    ]  # fmt: skip
    assert notes == []


def test_shell_pre_masks_only_places_that_exist():
    fake = FakeHost(dirs={"/tmp", "/home/u", "/w/ws"})
    pre, _ = runner.build_shell_pre(config(), "/w/ws", fake.host())
    assert [pre[i + 1] for i, a in enumerate(pre) if a == "--tmpfs"] == ["/tmp", "/home/u"]
    gone = FakeHost(
        dirs={"/tmp", "/w/ws"}
    )  # ホームが無ければ覆えない (読み取り専用のルートに作れない)
    pre, _ = runner.build_shell_pre(config(), "/w/ws", gone.host())
    assert "/home/u" not in pre


def test_shell_pre_shows_only_existing_visible_paths_after_masking_home():
    fake = shell_fake(
        dirs={"/home/u/.local/bin", "/home/u/.cache/uv"}, files={"/home/u/.gitconfig"}
    )
    cfg = config(
        """
        version = 1
        [visible]
        read = ["~/.local/bin", "~/.gitconfig", "~/.cargo", "/opt/missing"]
        write = ["~/.cache/uv", "~/.npm"]
        """
    )
    pre, _ = runner.build_shell_pre(cfg, "/w/ws", fake.host())
    home_mask = pre.index("/home/u")
    shown = [(pre[i], pre[i + 1]) for i, a in enumerate(pre) if a in ("--ro-bind", "--bind")]
    assert shown == [
        ("--ro-bind", "/"),
        ("--ro-bind", "/home/u/.local/bin"),
        ("--ro-bind", "/home/u/.gitconfig"),
        ("--bind", "/home/u/.cache/uv"),
        ("--bind", "/w/ws"),
    ]
    assert pre.index("/home/u/.local/bin") > home_mask  # 覆った後に重ねる (先だと隠れる)
    assert pre.index("/w/ws") > pre.index("/home/u/.cache/uv")  # 作業ディレクトリが最後


def test_shell_pre_resolves_symlinks_of_home_work_and_visible_paths():
    fake = FakeHost(
        dirs={"/tmp", "/data/home", "/data/ws", "/data/mise"},
        links={"/home/u": "/data/home", "/w/ws": "/data/ws", "/data/home/.mise": "/data/mise"},
    )
    cfg = config('version = 1\n[visible]\nread = ["~/.mise"]\n')
    fake.links["/home/u/.mise"] = "/data/mise"
    pre, _ = runner.build_shell_pre(cfg, "/w/ws", fake.host())
    assert "/data/home" in pre and "/data/ws" in pre and "/data/mise" in pre
    assert "/home/u" not in pre and "/w/ws" not in pre


def test_shell_pre_recreates_the_symlink_of_a_visible_path_inside_the_masked_home():
    """~/papers -> /data/papers を見せるとき、実体を重ねるだけでは ~/papers が内側に無い。リンクも作り直す。"""
    fake = shell_fake(dirs={"/data/papers"}, links={"/home/u/papers": "/data/papers"})
    cfg = config('version = 1\n[visible]\nread = ["~/papers"]\n')
    pre, _ = runner.build_shell_pre(cfg, "/w/ws", fake.host())
    i = pre.index("--symlink")
    assert pre[i : i + 3] == ["--symlink", "/data/papers", "/home/u/papers"]
    assert pre[i + 3 : i + 6] == ["--ro-bind", "/data/papers", "/data/papers"]  # リンクの先を重ねる
    assert i > pre.index("/home/u")  # ホームを覆った後に作る


def test_shell_pre_recreates_the_first_symlink_on_the_path_when_a_parent_is_a_link():
    fake = shell_fake(
        dirs={"/mnt/d/data/sub"},
        links={"/home/u/data": "/mnt/d/data", "/home/u/data/sub": "/mnt/d/data/sub"},
    )
    cfg = config('version = 1\n[visible]\nwrite = ["~/data/sub"]\n')
    pre, _ = runner.build_shell_pre(cfg, "/w/ws", fake.host())
    assert pre[pre.index("--symlink") : pre.index("--symlink") + 3] == [
        "--symlink",
        "/mnt/d/data",
        "/home/u/data",
    ]
    assert pre[pre.index("/mnt/d/data/sub") - 1 : pre.index("/mnt/d/data/sub") + 2] == [
        "--bind",
        "/mnt/d/data/sub",
        "/mnt/d/data/sub",
    ]


def test_shell_pre_does_not_mistake_normalisation_for_a_symlink():
    """~/./papers や // は、リンクではない。--symlink を作らず、通常どおり実体を重ねる。"""
    fake = shell_fake(dirs={"/home/u/papers"})
    for raw in ("~/./papers", "~//papers", "/home/u/./papers"):
        cfg = config(f'version = 1\n[visible]\nread = ["{raw}"]\n')
        pre, _ = runner.build_shell_pre(cfg, "/w/ws", fake.host())
        assert "--symlink" not in pre, raw
        assert pre[pre.index("/home/u/papers") - 1 : pre.index("/home/u/papers") + 2] == [
            "--ro-bind",
            "/home/u/papers",
            "/home/u/papers",
        ], raw


def test_shell_pre_recreates_a_chain_of_symlinks_through_masked_places():
    """~/a -> /mnt/a、/mnt/a/b -> /srv/b のとき、~/a/b から使えるよう、両方のリンクを作り直す。"""
    fake = shell_fake(
        dirs={"/srv/b", "/mnt/a"},
        links={"/home/u/a": "/mnt/a", "/mnt/a/b": "/srv/b", "/home/u/a/b": "/srv/b"},
    )
    cfg = config('version = 1\n[visible]\nread = ["~/a/b"]\n')
    pre, _ = runner.build_shell_pre(cfg, "/w/ws", fake.host())
    links = [pre[i : i + 3] for i, a in enumerate(pre) if a == "--symlink"]
    assert links == [
        ["--symlink", "/mnt/a", "/home/u/a"],
        ["--symlink", "/srv/b", "/mnt/a/b"],
    ]
    binds = [pre[i : i + 3] for i, a in enumerate(pre) if a == "--ro-bind"]
    assert ["--ro-bind", "/srv/b", "/srv/b"] in binds


def test_shell_pre_recreates_a_link_for_a_path_with_exactly_two_leading_slashes():
    """//home/u/papers (先頭がちょうど 2 本の /) でも、書いた名前から読めるよう、リンクを作り直す。normpath は先頭の // を残す。"""
    fake = shell_fake(dirs={"/srv/papers"}, links={"/home/u/papers": "/srv/papers"})
    cfg = config('version = 1\n[visible]\nread = ["//home/u/papers"]\n')
    pre, _ = runner.build_shell_pre(cfg, "/w/ws", fake.host())
    assert pre[pre.index("--symlink") : pre.index("--symlink") + 3] == [
        "--symlink",
        "/srv/papers",
        "/home/u/papers",
    ]


def test_shell_pre_recreates_a_link_when_home_has_a_trailing_slash():
    """HOME=/home/u/ (末尾の /) でも、書いた名前 ~/papers から読めるよう、リンクを作り直す。"""
    fake = FakeHost(
        dirs={"/tmp", "/home/u", "/w/ws", "/srv/papers"},
        links={"/home/u/papers": "/srv/papers"},
        home="/home/u/",
    )
    cfg = config('version = 1\n[visible]\nread = ["~/papers"]\n')
    pre, _ = runner.build_shell_pre(cfg, "/w/ws", fake.host())
    assert pre[pre.index("--symlink") : pre.index("--symlink") + 3] == [
        "--symlink",
        "/srv/papers",
        "/home/u/papers",
    ]


def test_shell_pre_maps_an_absolute_path_through_a_symlinked_home():
    """HOME 自体がリンク (/home/u -> /data/home) のとき、絶対表記 /home/u/papers でも、覆ったホームの中にリンクを作る。"""
    fake = FakeHost(
        dirs={"/tmp", "/data/home", "/w/ws", "/data/papers"},
        links={
            "/home/u": "/data/home",
            "/home/u/papers": "/data/papers",
            "/data/home/papers": "/data/papers",
        },
    )
    cfg = config('version = 1\n[visible]\nread = ["/home/u/papers"]\n')
    pre, _ = runner.build_shell_pre(cfg, "/w/ws", fake.host())
    assert pre[pre.index("--symlink") : pre.index("--symlink") + 3] == [
        "--symlink",
        "/data/papers",
        "/data/home/papers",
    ]


def test_shell_pre_adds_no_symlink_for_links_outside_the_masked_places():
    fake = shell_fake(dirs={"/srv/x"}, links={"/opt/x": "/srv/x"})
    cfg = config('version = 1\n[visible]\nread = ["/opt/x"]\n')
    pre, _ = runner.build_shell_pre(cfg, "/w/ws", fake.host())
    assert "--symlink" not in pre  # 覆っていない場所のリンクは、ルートの重ねに残っている
    assert pre[pre.index("/srv/x") - 1 : pre.index("/srv/x") + 2] == [
        "--ro-bind",
        "/srv/x",
        "/srv/x",
    ]


@pytest.mark.parametrize("cwd", ["/", "/home", "/home/u"])
def test_shell_pre_refuses_a_workspace_that_contains_the_home(cwd):
    fake = shell_fake(dirs={"/home"})
    with pytest.raises(runner.RunnerError, match="広すぎる"):
        runner.build_shell_pre(config(), cwd, fake.host())


@pytest.mark.parametrize("entry", ["/home", "/home/u"])
@pytest.mark.parametrize("key", ["read", "write"])
def test_shell_pre_refuses_visible_paths_that_would_show_the_whole_home(key, entry):
    fake = shell_fake(dirs={"/home"})
    cfg = config(f'version = 1\n[visible]\n{key} = ["{entry}"]\n')
    with pytest.raises(runner.RunnerError, match="visible"):
        runner.build_shell_pre(cfg, "/w/ws", fake.host())


def test_shell_pre_allows_a_workspace_inside_a_masked_root_and_visible_outside_home():
    fake = FakeHost(dirs={"/tmp", "/mnt", "/mnt/d", "/mnt/d/data", "/home/u", "/mnt/d/proj"})
    cfg = config('version = 1\n[visible]\nread = ["/mnt/d/data"]\n')
    pre, _ = runner.build_shell_pre(cfg, "/mnt/d/proj", fake.host())
    assert (
        pre.index("/mnt") < pre.index("/mnt/d/data") < pre.index("/mnt/d/proj")
    )  # 覆った後に重ねる


def worktree_fake(**texts):
    base = {
        "/w/wt/.git": "gitdir: /w/main/.git/worktrees/wt\n",
        "/w/main/.git/worktrees/wt/gitdir": "/w/wt/.git\n",
        "/w/main/.git/worktrees/wt/commondir": "../..\n",
    }
    base.update(texts)
    return shell_fake(
        dirs={"/w/wt", "/w/main/.git", "/w/main/.git/objects", "/w/main/.git/worktrees/wt"},
        files={
            "/w/wt/.git",
            "/w/main/.git/HEAD",
            "/w/main/.git/worktrees/wt/HEAD",
            "/w/main/.git/worktrees/wt/gitdir",
            "/w/main/.git/worktrees/wt/commondir",
        },
        texts=base,
    )


def test_shell_pre_gives_a_worktree_its_shared_git_directory():
    pre, notes = runner.build_shell_pre(config(), "/w/wt", worktree_fake().host())
    assert notes == []
    assert pre[pre.index("/w/wt") + 2 : pre.index("--chdir")] == [
        "--bind",
        "/w/main/.git",
        "/w/main/.git",
        "--bind",
        "/w/main/.git/worktrees/wt",
        "/w/main/.git/worktrees/wt",
    ]


def test_shell_pre_protects_hooks_and_config_of_a_worktree_through_build_extra():
    fake = worktree_fake()
    fake.dirs |= {"/w/main/.git/hooks"}
    fake.files |= {"/w/main/.git/config", "/w/main/.git/worktrees/wt/config.worktree"}
    pre, _ = runner.build_shell_pre(config(), "/w/wt", fake.host())
    extra = runner.build_extra(config(), pre, fake.host())
    protected = [extra[i + 1] for i, a in enumerate(extra) if a == "--ro-bind"]
    assert "/w/main/.git/hooks" in protected and "/w/main/.git/config" in protected
    assert "/w/main/.git/worktrees/wt/config.worktree" in protected


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        # エージェントが .git ファイルを書き換えて、他の場所を指させても、渡さない
        ({"/w/wt/.git": "gitdir: /home/u/.ssh\n"}, "形でない"),
        ({"/w/wt/.git": "gitdir: /w/other/.git\n"}, "形でない"),
        ({"/w/wt/.git": "not a gitdir line\n"}, "gitdir: で始まらない"),
        (
            {"/w/main/.git/worktrees/wt/gitdir": "/w/elsewhere/.git\n"},
            "back-reference",
        ),  # 登録先が別
        ({"/w/main/.git/worktrees/wt/commondir": ""}, "commondir が無い"),
        ({"/w/main/.git/worktrees/wt/commondir": "../../../x\n"}, "位置から決まる"),
    ],
)
def test_shell_pre_does_not_trust_a_rewritten_git_file(override, reason):
    pre, notes = runner.build_shell_pre(config(), "/w/wt", worktree_fake(**override).host())
    assert len([a for a in pre if a == "--bind"]) == 1  # 作業ディレクトリだけ
    assert any(reason in n for n in notes), notes


def test_shell_pre_does_not_trust_a_registration_forged_inside_the_workspace():
    """作業ディレクトリの中に、.git・gitdir・commondir を作って自己証明しても、外の場所を書き込み可にしない。

    (祖先 /srv/shared に HEAD と objects があれば、形の検証だけでは通ってしまう)
    """
    work = "/srv/shared/worktrees/job"
    fake = shell_fake(
        dirs={work, "/srv/shared", "/srv/shared/objects"},
        files={f"{work}/.git", "/srv/shared/HEAD", f"{work}/HEAD"},
        texts={
            f"{work}/.git": "gitdir: .\n",
            f"{work}/gitdir": f"{work}/.git\n",
            f"{work}/commondir": "../..\n",
        },
    )
    pre, notes = runner.build_shell_pre(config(), work, fake.host())
    assert "/srv/shared" not in pre
    assert any("書ける場所" in n for n in notes), notes


def test_shell_pre_does_not_trust_a_registration_inside_a_writable_visible_directory():
    """形 (<共有 .git>/worktrees/<名前>) を満たしても、登録が書き込み可の visible の中にあれば信じない。"""
    reg, common = "/w/cache/main/.git/worktrees/reg", "/w/cache/main/.git"
    fake = worktree_fake(
        **{
            "/w/wt/.git": f"gitdir: {reg}\n",
            f"{reg}/gitdir": "/w/wt/.git\n",
            f"{reg}/commondir": "../..\n",
        }
    )
    fake.dirs |= {"/w/cache", common, f"{common}/objects", reg}
    fake.files |= {f"{common}/HEAD", f"{reg}/HEAD", f"{reg}/gitdir", f"{reg}/commondir"}
    cfg = config('version = 1\n[visible]\nwrite = ["/w/cache"]\n')
    pre, notes = runner.build_shell_pre(cfg, "/w/wt", fake.host())
    binds = [pre[i + 1] for i, a in enumerate(pre) if a == "--bind"]
    assert binds == [
        "/w/cache",
        "/w/wt",
    ]  # visible.write と作業ディレクトリだけ。git の領域は渡さない
    assert any("書ける場所" in n for n in notes), notes


def test_shell_pre_does_not_give_a_shared_git_directory_that_contains_the_workspace():
    fake = worktree_fake(**{"/w/main/.git/sub/.git": "gitdir: /w/main/.git/worktrees/wt\n"})
    fake.files |= {"/w/main/.git/sub/.git"}
    fake.texts["/w/main/.git/worktrees/wt/gitdir"] = "/w/main/.git/sub/.git\n"
    pre, notes = runner.build_shell_pre(config(), "/w/main/.git/sub", fake.host())
    assert len([a for a in pre if a == "--bind"]) == 1  # 作業ディレクトリだけ
    assert any("含む" in n for n in notes), notes


def test_shell_pre_requires_the_gitdir_to_be_a_direct_child_of_worktrees():
    """gitdir は <共有 .git>/worktrees/<名前> の直接の子。深い場所や別の名前の場所を、祖先の git ディレクトリの登録に見せかけられない。"""
    victim = "/srv/victim"  # HEAD と objects のある、別の git ディレクトリ
    for gitdir in (f"{victim}/x/y", f"{victim}/worktrees/a/b", f"{victim}/worktree/y"):
        fake = worktree_fake(
            **{
                "/w/wt/.git": f"gitdir: {gitdir}\n",
                f"{gitdir}/gitdir": "/w/wt/.git\n",
                f"{gitdir}/commondir": "../..\n",
            }
        )
        fake.dirs |= {victim, f"{victim}/objects", gitdir}
        fake.files |= {
            f"{victim}/HEAD",
            f"{gitdir}/HEAD",
            f"{gitdir}/gitdir",
            f"{gitdir}/commondir",
        }
        pre, notes = runner.build_shell_pre(config(), "/w/wt", fake.host())
        assert victim not in pre, gitdir
        assert any("形でない" in n for n in notes), (gitdir, notes)


def test_shell_pre_does_not_follow_a_rewritten_commondir_to_another_git_directory():
    """正規の登録を一度渡した後 (gitdir は書き込み可)、commondir を書き換えて別の git ディレクトリへ向けても、渡さない。"""
    victim = "/srv/victim"
    fake = worktree_fake(**{"/w/main/.git/worktrees/wt/commondir": "../../../../../srv/victim\n"})
    fake.dirs |= {victim, f"{victim}/objects"}
    fake.files |= {f"{victim}/HEAD"}
    pre, notes = runner.build_shell_pre(config(), "/w/wt", fake.host())
    assert victim not in pre
    assert any("commondir" in n for n in notes), notes


@pytest.mark.parametrize("which", ["gitdir", "commondir"])
def test_shell_pre_does_not_trust_registration_files_that_are_writable_even_alone(which):
    """登録のディレクトリが書けなくても、読む 2 つのファイルだけが書き込み可 (visible.write) なら、中身を偽造できる。"""
    reg = "/w/main/.git/worktrees/wt"
    fake = worktree_fake()
    cfg = config(f'version = 1\n[visible]\nwrite = ["{reg}/{which}"]\n')
    pre, notes = runner.build_shell_pre(cfg, "/w/wt", fake.host())
    assert (
        len([a for a in pre if a == "--bind"]) == 2
    )  # visible.write の 1 件と作業ディレクトリ。git の領域は渡さない
    assert any("書ける場所" in n for n in notes), notes


def test_shell_pre_does_not_trust_a_registration_file_that_links_into_the_workspace():
    fake = worktree_fake()
    fake.links["/w/main/.git/worktrees/wt/gitdir"] = "/w/wt/forged-gitdir"
    pre, notes = runner.build_shell_pre(config(), "/w/wt", fake.host())
    assert "/w/main/.git" not in pre
    assert any("書ける場所" in n for n in notes), notes


# --- --status (いま効いている設定の一覧) -----------------------------------------


def _lines(result):
    """describe の戻り値 (行, 起動できるか) の、行だけ。"""
    return result[0]


def _status_env(tmp_path, shared="version = 1\n", local=None):
    conf = tmp_path / "runner.toml"
    conf.write_text(shared, encoding="utf-8")
    if local is not None:
        (tmp_path / "runner.local.toml").write_text(local, encoding="utf-8")
    return {runner.CONFIG_ENV: str(conf)}


def test_policy_snapshot_exports_expanded_and_resolved_boundaries_and_rejects_home_in_visible(
    tmp_path,
):
    """pi-sandbox-toggle が参照する境界スナップショット: runner.toml + runner.local.toml を合成し、リンク解決先も含めて出す。"""
    env = _status_env(
        tmp_path,
        shared='version = 1\n[visible]\nread = ["~/.cargo"]\n[hide]\ndirs = ["~/.ssh"]\nfiles = ["~/.bash_history"]\n',
        local='version = 1\n[visible]\nwrite = ["/opt/cache"]\n[hide]\nfiles = ["~/secret-link"]\n',
    )
    fake = shell_fake(
        dirs={"/home/u/.ssh", "/real/cache"},
        files={"/real/secret.txt"},
        links={"/opt/cache": "/real/cache", "/home/u/secret-link": "/real/secret.txt"},
    )
    snap = runner.policy_snapshot(env, fake.host())
    assert "/home/u/.cargo" in snap["visible_read"]
    assert "/opt/cache" in snap["visible_write"] and "/real/cache" in snap["visible_write"]
    assert "/home/u/.ssh" in snap["hide_dirs"]
    assert "/home/u/secret-link" in snap["hide_files"] and "/real/secret.txt" in snap["hide_files"]
    assert "/home/u" in snap["mask_roots"] and "/tmp" in snap["mask_roots"]
    assert snap["git_protect"] is True

    bad_env = _status_env(tmp_path, shared='version = 1\n[visible]\nread = ["/home/u"]\n')
    with pytest.raises(runner.RunnerError, match="ホーム"):
        runner.policy_snapshot(bad_env, fake.host())


@linux_only
def test_policy_json_cli_prints_json_and_fails_on_broken_config(tmp_path, capsys, monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("--policy-json は bwrap を起動しない")

    monkeypatch.setattr(runner.os, "execv", boom)
    env = _status_env(tmp_path, shared='version = 1\n[hide]\ndirs = ["~/.ssh"]\n')
    assert runner.main(["--policy-json"], {**env, "HOME": str(tmp_path)}) == 0
    payload = json.loads(capsys.readouterr().out)
    assert f"{tmp_path}/.ssh" in payload["hide_dirs"]

    broken = _status_env(tmp_path, shared="version = 99\n")
    assert runner.main(["--policy-json"], {**broken, "HOME": str(tmp_path)}) == 2
    assert "pi-sandbox-runner:" in capsys.readouterr().err


def test_status_flags_only_missing_entries_added_on_this_machine(tmp_path):
    """無い場所は黙って飛ばされる。このマシンの追記だけ ✗ で警告し、共有の既定 (入れていない道具) は - にとどめる。"""
    env = _status_env(
        tmp_path,
        shared='version = 1\n[visible]\nread = ["~/.cargo"]\n[hide]\ndirs = ["~/.kube"]\n',
        local='version = 1\n[visible]\nread = ["~/papres", "~/papers"]\n[hide]\nfiles = ["~/typo-token"]\n',
    )
    fake = shell_fake(dirs={"/home/u/papers"})
    text = "\n".join(_lines(runner.describe(env, fake.host(), "/w/ws", offline=False)))
    assert "~/papres ✗ 存在しない (綴りを確かめる)" in text  # 追記の綴りの誤り
    assert (
        "~/typo-token ✗ 存在しない (綴りを確かめる)" in text
    )  # hide の綴りの誤りは、秘密を隠せないので特に重要
    assert "~/papers ✓" in text
    assert "~/.cargo -" in text and "~/.kube -" in text  # 共有の既定。警告しない
    assert "~/.cargo ✗" not in text and "~/.kube ✗" not in text
    assert "runner.local.toml: あり" in text


def test_status_reports_network_gpu_workdir_and_env(tmp_path):
    env = _status_env(
        tmp_path, 'version = 1\n[gpu]\ndevices = ["auto"]\n[env]\nunset = ["A_TOKEN"]\n'
    )
    fake = shell_fake(files={"/dev/dxg"})
    on = "\n".join(_lines(runner.describe(env, fake.host(), "/w/ws", offline=False)))
    off = "\n".join(_lines(runner.describe(env, fake.host(), "/w/ws", offline=True)))
    assert "通信: 開いている" in on and "通信: 遮断 (--offline)" in off
    assert "GPU: /dev/dxg" in on
    assert "作業ディレクトリ: /w/ws (書き込み可)" in on
    assert "消す環境変数: A_TOKEN" in on
    assert "runner.local.toml: なし" in on


def test_status_says_so_when_no_gpu_is_passed(tmp_path):
    env = _status_env(tmp_path, 'version = 1\n[gpu]\ndevices = ["auto"]\n')
    text = "\n".join(_lines(runner.describe(env, shell_fake().host(), "/w/ws", offline=False)))
    assert "GPU: 渡さない (設定のデバイスが見つからない)" in text


def test_status_explains_why_the_workdir_cannot_start(tmp_path):
    """ホームを含む場所では起動できない。起動してから知るのではなく、--status で理由を見る。戻り値でも、起動できないと伝える。"""
    env = _status_env(tmp_path)
    lines, startable = runner.describe(env, shell_fake().host(), "/home", offline=False)
    assert "この場所では起動できない" in "\n".join(lines)
    assert startable is False
    assert runner.describe(env, shell_fake().host(), "/w/ws", offline=False)[1] is True


def test_status_shows_the_git_note_for_the_workdir(tmp_path):
    """worktree の .git を渡せない理由 (git が動かない理由) も、作業ディレクトリの注意として見える。"""
    env = _status_env(tmp_path)
    fake = worktree_fake(**{"/w/wt/.git": "gitdir: /home/u/.ssh\n"})
    text = "\n".join(_lines(runner.describe(env, fake.host(), "/w/wt", offline=False)))
    assert "注意: .git の領域を渡さない" in text


@linux_only
def test_status_fails_when_the_config_is_broken(tmp_path, capsys):
    env = _status_env(tmp_path, "version = 2\n")
    code = runner.main(["--status"], {**env, "HOME": str(tmp_path)})
    assert code == 2
    assert "pi-sandbox-runner:" in capsys.readouterr().err


@linux_only
@pytest.mark.parametrize(
    ("args", "offline"), [(["--status"], False), (["--offline", "--status"], True)]
)
def test_status_main_prints_and_never_starts_bwrap(tmp_path, capsys, monkeypatch, args, offline):
    env = _status_env(tmp_path)

    def boom(*_a, **_k):
        raise AssertionError("--status は bwrap を起動しない")

    monkeypatch.setattr(runner.os, "execv", boom)
    monkeypatch.setattr(runner, "find_bwrap", boom)
    monkeypatch.chdir(tmp_path)
    code = runner.main(args, {**env, "HOME": str(tmp_path.parent)})
    out = capsys.readouterr().out
    assert code == 0
    assert ("通信: 遮断" in out) is offline


@linux_only
@pytest.mark.parametrize("where", ["home", "above_home", "visible_is_home"])
def test_status_main_fails_when_the_workdir_cannot_start(tmp_path, capsys, monkeypatch, where):
    """起動できない場所・設定では、一覧を出したうえで、成功 (0) を返さない。"""
    home = tmp_path / "home"
    (home / "sub").mkdir(parents=True)
    visible = (
        f'version = 1\n[visible]\nread = ["{home}"]\n'
        if where == "visible_is_home"
        else "version = 1\n"
    )
    env = _status_env(tmp_path, visible)
    monkeypatch.chdir(
        {"home": home, "above_home": tmp_path, "visible_is_home": home / "sub"}[where]
    )
    code = runner.main(["--status"], {**env, "HOME": str(home)})
    captured = capsys.readouterr()
    assert code == 2
    if where == "visible_is_home":
        assert "起動できない" in captured.out
    else:
        assert "この場所では起動できない" in captured.out


@linux_only
@pytest.mark.parametrize("args", [["--status", "x"], ["--status", "-c", "true"], ["--statuss"]])
def test_status_is_not_mixed_with_other_arguments(tmp_path, capsys, args):
    env = _status_env(tmp_path)
    assert runner.main(args, {**env, "HOME": str(tmp_path)}) == 2
    assert "使い方" in capsys.readouterr().err


def test_shell_pre_needs_nothing_for_a_plain_git_directory_inside_the_workspace():
    fake = shell_fake(dirs={"/w/ws/.git"}, files={"/w/ws/.git/HEAD"})
    pre, notes = runner.build_shell_pre(config(), "/w/ws", fake.host())
    assert notes == [] and len([a for a in pre if a == "--bind"]) == 1


# --- 最終のコマンド ------------------------------------------------------------


def test_build_command_puts_extras_after_the_dev_mount_and_before_the_separator(tmp_path):
    """--dev /dev の後に置かないと、GPU のデバイスが隠れる。"""
    conf = tmp_path / "runner.toml"
    conf.write_text('version = 1\n[gpu]\ndevices = ["auto"]\n', encoding="utf-8")
    fake = shell_fake(files={"/dev/dxg"})
    command, _ = runner.build_command(
        ["-c", "python3 job.py"], {"PI_SANDBOX_RUNNER_CONFIG": str(conf)}, fake.host(), "/w/ws"
    )
    assert command[0] == "bwrap"
    assert command.index("--dev") < command.index("--dev-bind") < command.index("--")
    assert command[-4:] == ["--", "/bin/bash", "-c", "python3 job.py"]


def test_build_command_passes_the_original_path_into_the_box_and_hides_the_carrier(tmp_path):
    """pib は、pi 自身 (囲いの外) の PATH から作業ツリーの中を除き、元の PATH を PIB_ORIG_PATH に入れる。
    中のコマンドには元の PATH を渡し、運び役の変数は渡さない。"""
    conf = tmp_path / "runner.toml"
    conf.write_text(MINIMAL, encoding="utf-8")
    base = {"PI_SANDBOX_RUNNER_CONFIG": str(conf)}
    with_orig, _ = runner.build_command(
        ["-c", "true"],
        {**base, "PIB_ORIG_PATH": "/w/.venv/bin:/usr/bin"},
        shell_fake().host(),
        "/w/ws",
    )
    i = with_orig.index("PATH")
    assert with_orig[i - 1 : i + 2] == ["--setenv", "PATH", "/w/.venv/bin:/usr/bin"]
    assert (
        with_orig[with_orig.index("PIB_ORIG_PATH") - 1] == "--unsetenv"
    )  # 運び役の変数は、中へは渡さない
    without, _ = runner.build_command(["-c", "true"], base, shell_fake().host(), "/w/ws")
    assert "PATH" not in without and "PIB_ORIG_PATH" not in without


def test_build_command_lets_env_unset_path_win_over_the_original_path(tmp_path):
    """設定で PATH を消す指定があるなら、元の PATH の復元で上書きしない (運び役の変数は、どちらでも渡さない)。"""
    conf = tmp_path / "runner.toml"
    conf.write_text('version = 1\n[env]\nunset = ["PATH"]\n', encoding="utf-8")
    env = {"PI_SANDBOX_RUNNER_CONFIG": str(conf), "PIB_ORIG_PATH": "/usr/bin"}
    command, _ = runner.build_command(["-c", "true"], env, shell_fake().host(), "/w/ws")
    setenv_names = [command[i + 1] for i, a in enumerate(command) if a == "--setenv"]
    assert "PATH" not in setenv_names and "MISE_STATE_DIR" in setenv_names  # 他の固定の変数は渡る
    assert command[command.index("--unsetenv") : command.index("--unsetenv") + 2] == [
        "--unsetenv",
        "PATH",
    ]
    assert "PIB_ORIG_PATH" in command  # 運び役は、どちらでも消す


def test_build_command_unsets_the_variables_matching_the_name_patterns(tmp_path):
    """名前の型 (*_TOKEN など) に当たる、いまの環境変数を消す。型に当たらない名前 (PATH・HOME・MONKEY) は渡る。"""
    conf = tmp_path / "runner.toml"
    conf.write_text(
        'version = 1\n[env]\nunset = ["EXACT_NAME"]\n'
        'unset_patterns = ["*_TOKEN", "*_KEY", "*PASSWORD*", "BW_*"]\n',
        encoding="utf-8",
    )
    env = {
        "PI_SANDBOX_RUNNER_CONFIG": str(conf),
        "PATH": "/usr/bin",
        "HOME": "/home/u",
        "MONKEY": "x",  # *_KEY には当たらない (_ が無い)
        "T3_MCP_BEARER_TOKEN": "x",
        "my_api_key": "x",  # 小文字も拾う
        "DB_PASSWORD_FILE": "x",
        "BW_SESSION": "x",
        "BWRAP_NOTE": "x",  # BW_ ではない
    }
    command, _ = runner.build_command(["-c", "true"], env, shell_fake().host(), "/w/ws")
    unset = [command[i + 1] for i, a in enumerate(command) if a == "--unsetenv"]
    assert unset[0] == "EXACT_NAME"  # 名前の一覧が先
    assert set(unset) == {
        "EXACT_NAME",
        "T3_MCP_BEARER_TOKEN",
        "my_api_key",
        "DB_PASSWORD_FILE",
        "BW_SESSION",
    }


def test_a_name_pattern_matching_path_beats_the_original_path_restore(tmp_path):
    """PATH が環境に無く PIB_ORIG_PATH だけがあっても、PATH に当たる型 (PA?H) は、復元した PATH を消す。"""
    conf = tmp_path / "runner.toml"
    conf.write_text('version = 1\n[env]\nunset_patterns = ["PA?H"]\n', encoding="utf-8")
    env = {"PI_SANDBOX_RUNNER_CONFIG": str(conf), "PIB_ORIG_PATH": "/usr/bin"}
    command, _ = runner.build_command(["-c", "true"], env, shell_fake().host(), "/w/ws")
    setenv_names = [command[i + 1] for i, a in enumerate(command) if a == "--setenv"]
    unset = [command[i + 1] for i, a in enumerate(command) if a == "--unsetenv"]
    assert "PATH" not in setenv_names and "PATH" in unset


def test_matching_env_names_returns_names_only_and_sorted():
    env = {"B_TOKEN": "secret-b", "A_TOKEN": "secret-a", "OTHER": "x"}
    assert runner.matching_env_names(env, ["*_TOKEN"]) == ["A_TOKEN", "B_TOKEN"]
    assert runner.matching_env_names(env, []) == []


def test_build_command_removes_an_empty_carrier_variable_too(tmp_path):
    conf = tmp_path / "runner.toml"
    conf.write_text(MINIMAL, encoding="utf-8")
    env = {"PI_SANDBOX_RUNNER_CONFIG": str(conf), "PIB_ORIG_PATH": ""}
    command, _ = runner.build_command(["-c", "true"], env, shell_fake().host(), "/w/ws")
    assert "PIB_ORIG_PATH" in command and "PATH" not in [
        command[i + 1] for i, x in enumerate(command) if x == "--setenv"
    ]


def test_build_command_orders_visible_before_hide_so_hide_wins(tmp_path):
    conf = tmp_path / "runner.toml"
    conf.write_text(
        'version = 1\n[visible]\nread = ["~/.config/git"]\n[hide]\nfiles = ["~/.config/git/credentials"]\n',
        encoding="utf-8",
    )
    fake = shell_fake(dirs={"/home/u/.config/git"}, files={"/home/u/.config/git/credentials"})
    command, _ = runner.build_command(
        ["-c", "true"], {"PI_SANDBOX_RUNNER_CONFIG": str(conf)}, fake.host(), "/w/ws"
    )
    shown = command.index("/home/u/.config/git")
    hidden = command.index("/home/u/.config/git/credentials")
    assert shown < hidden and command[hidden - 2 : hidden + 1] == [
        "--ro-bind",
        "/dev/null",
        "/home/u/.config/git/credentials",
    ]


def test_build_command_adds_env_and_offline_flags(tmp_path):
    conf = tmp_path / "runner.toml"
    conf.write_text('version = 1\n[env]\nunset = ["GH_TOKEN", "SSH_AUTH_SOCK"]\n', encoding="utf-8")
    env = {"PI_SANDBOX_RUNNER_CONFIG": str(conf)}
    online, _ = runner.build_command(["-c", "true"], env, shell_fake().host(), "/w/ws")
    assert "--unshare-net" not in online
    assert online[online.index("--unsetenv") : online.index("--setenv")] == [
        "--unsetenv",
        "GH_TOKEN",
        "--unsetenv",
        "SSH_AUTH_SOCK",
    ]
    assert online[online.index("--setenv") : online.index("--setenv") + 6] == [
        "--setenv", "MISE_STATE_DIR", "/tmp/pib-mise-state",
        "--setenv", "MISE_TRUSTED_CONFIG_PATHS", "/w/ws",
    ]  # fmt: skip
    chained, _ = runner.build_command(
        ["-c", "true"],
        {**env, "MISE_TRUSTED_CONFIG_PATHS": "/opt/shared"},
        shell_fake().host(),
        "/w/ws",
    )
    assert chained[chained.index("MISE_TRUSTED_CONFIG_PATHS") + 1] == "/opt/shared:/w/ws"
    offline, _ = runner.build_command(
        ["--offline", "-c", "true"], env, shell_fake().host(), "/w/ws"
    )
    assert "--unshare-net" in offline and offline.index("--unshare-net") < offline.index("--")


def test_build_command_passes_the_command_as_one_argument(tmp_path):
    (tmp_path / "runner.toml").write_text(MINIMAL, encoding="utf-8")
    env = {"PI_SANDBOX_RUNNER_CONFIG": str(tmp_path / "runner.toml")}
    cmd = "echo 'a b'; cat <<EOF\n$HOME\nEOF"
    command, _ = runner.build_command(["-c", cmd], env, shell_fake().host(), "/w/ws")
    assert command[-3:] == ["/bin/bash", "-c", cmd]


# --- このマシンだけの追記 (runner.local.toml) ---------------------------------


def test_local_example_is_valid_and_adds_nothing_until_edited():
    """同梱の見本は、そのままコピーしても有効で、何も足さない (見本の行はコメントアウトしてある)。"""
    assert runner.parse_local(LOCAL_EXAMPLE.read_text(encoding="utf-8")) == runner.Additions()


def test_local_config_adds_after_the_shared_entries_without_duplicates():
    shared = config(
        'version = 1\n[gpu]\ndevices = ["auto"]\n[hide]\ndirs = ["~/.ssh"]\n'
        '[visible]\nread = ["~/.local/bin"]\n[env]\nunset = ["GH_TOKEN"]\nunset_patterns = ["*_TOKEN"]\n'
    )
    local = runner.parse_local(
        '[hide]\ndirs = ["~/notes", "~/.ssh"]\nfiles = ["~/.tok"]\n'
        '[visible]\nread = ["/mnt/d/data", "~/.local/bin"]\nwrite = ["/mnt/d/out"]\n'
        '[env]\nunset = ["MY_TOKEN", "GH_TOKEN"]\nunset_patterns = ["MYCORP_*", "*_TOKEN"]\n'
    )
    merged = runner.merge_local(shared, local)
    assert merged.gpu_devices == ("auto",)  # デバイスは local から増えない
    assert merged.hide_dirs == ("~/.ssh", "~/notes")  # 共有が先。重複は 1 つ
    assert merged.hide_files == ("~/.tok",)
    assert merged.visible_read == ("~/.local/bin", "/mnt/d/data")
    assert merged.visible_write == ("/mnt/d/out",)
    assert merged.env_unset == ("GH_TOKEN", "MY_TOKEN")
    assert merged.env_unset_patterns == ("*_TOKEN", "MYCORP_*")  # 共有が先。重複は 1 つ
    assert merged.docker_block is shared.docker_block and merged.git_protect is shared.git_protect


@pytest.mark.parametrize(
    ("table", "body"),
    [
        ("docker", "block = true"),
        ("git", "protect = true"),
        ("gpu", 'devices = ["/dev/nvidia0"]'),  # デバイスの公開は、local からは足せない
        ("gpu", 'devices = ["/dev/"]'),
    ],
)
def test_local_config_cannot_touch_the_settings_that_could_loosen_the_shared_ones(table, body):
    with pytest.raises(runner.RunnerError, match=f"\\[{table}\\] を変えられない"):
        runner.parse_local(f"[{table}]\n{body}\n")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("extra_args = []\n", "未知のキー"),
        ("version = 2\n", "version"),
        ('version = "1"\n', "version"),
        ("[hide]\ndirs = ['/']\n", "hide.dirs のパス"),
        ("[hide]\nfiles = ['relative']\n", "hide.files のパス"),
        ("[hide]\nextra = 1\n", "未知のキー"),
        ("[visible]\nread = ['/']\n", "visible.read のパス"),
        ("[visible]\nwrite = ['relative']\n", "visible.write のパス"),
        ("[env]\nunset = ['A B']\n", "環境変数の名前"),
        ("[hide\n", "TOML"),
    ],
)
def test_invalid_local_config_is_rejected(text, message):
    with pytest.raises(runner.RunnerError, match=message):
        runner.parse_local(text)


def test_local_config_may_omit_version_and_may_be_empty():
    assert runner.parse_local("") == runner.Additions()
    assert runner.parse_local("version = 1\n") == runner.Additions()


def test_load_config_reads_the_local_file_next_to_the_shared_one(tmp_path):
    shared = tmp_path / "runner.toml"
    shared.write_text('version = 1\n[hide]\ndirs = ["~/.ssh"]\n', encoding="utf-8")
    assert runner.load_config(shared).hide_dirs == ("~/.ssh",)  # 無くてよい
    (tmp_path / "runner.local.toml").write_text('[hide]\ndirs = ["~/notes"]\n', encoding="utf-8")
    assert runner.load_config(shared).hide_dirs == ("~/.ssh", "~/notes")


@linux_only
def test_load_config_follows_a_valid_symlink_for_the_local_file(tmp_path):
    (tmp_path / "runner.toml").write_text(MINIMAL, encoding="utf-8")
    real = tmp_path / "elsewhere.toml"
    real.write_text('[hide]\ndirs = ["~/notes"]\n', encoding="utf-8")
    (tmp_path / "runner.local.toml").symlink_to(real)
    assert runner.load_config(tmp_path / "runner.toml").hide_dirs == ("~/notes",)


# --- CLI (exec しない) ---------------------------------------------------------


def run_cli(args, env_extra=None, cwd=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PI_SANDBOX_RUNNER_", "PIB_"))}
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, str(RUNNER), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=cwd,
        timeout=60,
        check=False,
    )


@linux_only
def test_cli_dry_run_prints_final_command_for_the_current_directory(tmp_path):
    conf = tmp_path / "runner.toml"
    conf.write_text(
        "version = 1\n[docker]\nblock = false\n[git]\nprotect = false\n", encoding="utf-8"
    )
    work = tmp_path / "work"
    work.mkdir()
    env = {
        "PI_SANDBOX_RUNNER_CONFIG": str(conf),
        "PI_SANDBOX_RUNNER_DRYRUN": "1",
        "HOME": str(tmp_path / "home"),
    }
    result = run_cli(["-c", "echo hi"], env, cwd=work)
    assert result.returncode == 0, result.stderr
    command = json.loads(result.stdout)
    assert command[0] == "bwrap"
    assert command[1 : 1 + len(BASE)] == BASE
    assert command[command.index("--chdir") + 1] == str(work.resolve())
    assert command[-4:] == ["--", "/bin/bash", "-c", "echo hi"]


@linux_only
def test_cli_dry_run_contains_the_local_additions(tmp_path):
    (tmp_path / "runner.toml").write_text(MINIMAL, encoding="utf-8")
    notes = tmp_path / "notes"
    notes.mkdir()
    (tmp_path / "runner.local.toml").write_text(f'[hide]\ndirs = ["{notes}"]\n', encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    env = {
        "PI_SANDBOX_RUNNER_CONFIG": str(tmp_path / "runner.toml"),
        "PI_SANDBOX_RUNNER_DRYRUN": "1",
        "HOME": str(tmp_path / "home"),
    }
    result = run_cli(["-c", "true"], env, cwd=work)
    assert result.returncode == 0, result.stderr
    command = json.loads(result.stdout)
    assert ["--tmpfs", str(notes.resolve())] in [
        command[i : i + 2] for i in range(len(command) - 1)
    ]


@linux_only
@pytest.mark.parametrize(
    ("args", "conf_text", "needle"),
    [
        (["-c", "true"], None, "設定を読めない"),
        (["-c", "true"], "version = 9\n", "version"),
        (["echo", "hi"], MINIMAL, "使い方"),
        (["-c"], MINIMAL, "使い方"),
        (["-c", ""], MINIMAL, "コマンドが無い"),
    ],
)
def test_cli_fails_closed_before_running_anything(tmp_path, args, conf_text, needle):
    conf = tmp_path / "runner.toml"
    if conf_text is not None:
        conf.write_text(conf_text, encoding="utf-8")
    env = {"PI_SANDBOX_RUNNER_CONFIG": str(conf)}
    result = run_cli(args, env)
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.startswith("pi-sandbox-runner:")
    assert needle in result.stderr


@linux_only
def test_cli_refuses_to_run_with_the_home_as_the_working_directory(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (tmp_path / "runner.toml").write_text(MINIMAL, encoding="utf-8")
    env = {"PI_SANDBOX_RUNNER_CONFIG": str(tmp_path / "runner.toml"), "HOME": str(home)}
    result = run_cli(["-c", "true"], env, cwd=home)
    assert result.returncode == 2 and "広すぎる" in result.stderr


@linux_only
def test_cli_rejects_a_config_that_is_not_utf8_without_a_traceback(tmp_path):
    conf = tmp_path / "runner.toml"
    conf.write_bytes(b"version = 1\n# \xff\xfe\n")
    result = run_cli(["-c", "true"], {"PI_SANDBOX_RUNNER_CONFIG": str(conf)})
    assert result.returncode == 2
    assert result.stderr.startswith("pi-sandbox-runner:")
    assert "Traceback" not in result.stderr


@linux_only
@pytest.mark.parametrize(
    ("local_bytes", "needle"),
    [
        (b"[docker]\nblock = false\n", "[docker]"),
        (b"[gpu]\ndevices = ['/dev/']\n", "[gpu]"),
        (b"[hide\n", "TOML"),
        (b"# \xff\xfe\n", "設定を読めない"),
    ],
)
def test_cli_fails_closed_when_the_local_config_is_broken(tmp_path, local_bytes, needle):
    (tmp_path / "runner.toml").write_text(MINIMAL, encoding="utf-8")
    (tmp_path / "runner.local.toml").write_bytes(local_bytes)
    env = {"PI_SANDBOX_RUNNER_CONFIG": str(tmp_path / "runner.toml")}
    result = run_cli(["-c", "true"], env)
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.startswith("pi-sandbox-runner:")
    assert needle in result.stderr
    assert "Traceback" not in result.stderr


@linux_only
@pytest.mark.parametrize("kind", ["broken_symlink", "directory", "symlink_loop"])
def test_cli_fails_closed_when_the_local_entry_exists_but_cannot_be_read(tmp_path, kind):
    """エントリがあるのに読めないものを「設定なし」にしない (隠す指定が黙って消えるため)。"""
    (tmp_path / "runner.toml").write_text(MINIMAL, encoding="utf-8")
    entry = tmp_path / "runner.local.toml"
    if kind == "broken_symlink":
        entry.symlink_to(tmp_path / "gone.toml")
    elif kind == "directory":
        entry.mkdir()
    else:
        entry.symlink_to(entry.name)  # 自分自身を指すリンク
    env = {"PI_SANDBOX_RUNNER_CONFIG": str(tmp_path / "runner.toml")}
    result = run_cli(["-c", "true"], env)
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.startswith("pi-sandbox-runner:")
    assert "runner.local.toml" in result.stderr
    assert "Traceback" not in result.stderr


@linux_only
def test_config_defaults_to_the_users_directory_not_the_working_tree(tmp_path):
    """設定は ~/.config/pi-sandbox だけを読む。作業ツリーに置いた設定は読まない。"""
    home, work = tmp_path / "home", tmp_path / "work"
    (home / ".config" / "pi-sandbox").mkdir(parents=True)
    work.mkdir()
    (work / "runner.toml").write_text(MINIMAL, encoding="utf-8")
    (work / ".pi").mkdir()
    (work / ".pi" / "runner.toml").write_text(MINIMAL, encoding="utf-8")
    env = {"HOME": str(home), "XDG_CONFIG_HOME": "", "PI_SANDBOX_RUNNER_DRYRUN": "1"}
    result = run_cli(["-c", "true"], env, cwd=work)
    assert result.returncode == 2  # ホスト側に設定が無いので、作業ツリーのものでは動かない
    (home / ".config" / "pi-sandbox" / "runner.toml").write_text(MINIMAL, encoding="utf-8")
    assert run_cli(["-c", "true"], env, cwd=work).returncode == 0


# --- 実際の bwrap (使える環境だけ) --------------------------------------------


def _bwrap_usable() -> bool:
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        return False
    probe = subprocess.run(
        [bwrap, "--ro-bind", "/", "/", "true"], capture_output=True, timeout=30, check=False
    )
    return probe.returncode == 0


needs_bwrap = pytest.mark.skipif(
    sys.platform != "linux" or not _bwrap_usable(),
    reason="bwrap が使えない (user namespace が無いなど)",
)


def test_strict_launch_exhaustive_path_boundary():
    # 有界全探索。仕様側はコンポーネント列の前方一致で判定し、実コードの文字列照合を写さない。
    nodes = (
        "/", "/usr", "/usr/bin", "/usr/bin/work", "/usr/bin-work", "/jobs", "/jobs/w",
        "/jobs/w/fixture", "/jobs/w-shadow", "/jobs/.git", "/jobs/.git/refs", "/tmp/w",
        "/tmp/w/../q", "/jobs/w/", "//jobs/w", "jobs/w", "/jobs/./w", "/jobs//w",
    )

    def prefix(a, b):
        a, b = PurePosixPath(a).parts, PurePosixPath(b).parts
        return a == b[: len(a)]

    def clean(p):
        path = PurePosixPath(p)
        return (
            p.startswith("/") and not p.startswith("//") and str(path) == p
            and not {"..", ".git"}.intersection(path.parts)
            and all(not (prefix(p, r) or prefix(r, p)) for r in pib.STRICT_RUNTIME)
        )

    mounts = tuple(
        p for p in nodes if p.startswith("/") and not p.startswith("//")
        and str(PurePosixPath(p)) == p and ".." not in PurePosixPath(p).parts
    )
    decisions = set()
    for work, fixture, mount in itertools.product(nodes, nodes, mounts):
        expected = (
            clean(work) and clean(fixture) and not prefix(work, fixture)
            and not prefix(work, mount) and not prefix(fixture, mount)
        )
        try:
            pib._strict_validate_paths(work, (fixture,), (mount,))
        except pib.StrictFailure:
            actual = False
        else:
            actual = True
        assert actual == expected, (work, fixture, mount)
        decisions.add(actual)
    assert decisions == {False, True}

    # 実行資産に再帰 bind で運ばれるマウントは、親マスクがあるものだけ省ける。
    nodes = ("/usr/lib/wsl", "/usr/lib/wsl/lib", "/usr/lib/wsl/lib/data", "/usr/lib/wsl-ext",
             "/usr/lib64/compat", "/usr/lib-extra", "/run", "/usr/bin/tool")
    for selection in itertools.product((False, True), repeat=len(nodes)):
        mounts = [p for p, chosen in zip(nodes, selection, strict=True) if chosen]
        inside = {p for p in mounts if any(prefix(root, p) for root in pib.STRICT_RUNTIME)}
        expected = {p for p in inside if not any(q != p and prefix(q, p) for q in inside)}
        assert set(pib._strict_runtime_masks(mounts)) == expected, mounts
    with pytest.raises(pib.StrictFailure, match="独立したマウント"):
        pib._strict_runtime_masks(["/usr/lib"])


def test_strict_launch_never_treats_misordered_flag_as_pi_argv(capsys, monkeypatch):
    monkeypatch.setattr(pib, "parse_args", lambda *_: pytest.fail("通常 pib に降格した"))
    for pre in (["--offline"], ["--status"], ["--help"], ["x", "--offline"]):
        assert pib.main([*pre, "--t3-strict", "--worktree", "/work", "--", "/bin/true"]) == 125
        outcome = json.loads(capsys.readouterr().out)
        assert (outcome["status"], outcome["reasonCode"], outcome["retryable"]) == ("error", "INVALID_REQUEST", False)


def _strict_cli(work, *argv, fixtures=(), cwd=None, extra_env=None):
    flags = [item for fixture in fixtures for item in ("--fixture", str(fixture))]
    return subprocess.run(
        [sys.executable, "-I", "-S", str(PIB), "--t3-strict", "--worktree", str(work), *flags, "--", *argv],
        cwd=cwd, env={**os.environ, **(extra_env or {})}, capture_output=True,
        encoding="utf-8", timeout=20, check=False,
    )


@pytest.fixture
def strict_tree(tmp_path):
    work = tmp_path.resolve() / "active"
    work.mkdir()
    (work / ".git").write_text("gitdir: ../shared/.git/worktrees/active\n", encoding="utf-8")
    (work / "local").write_text("worktree", encoding="utf-8")
    return work


@linux_only
def test_strict_launch_rejects_missing_runner_without_executing(strict_tree, capsys, monkeypatch):
    monkeypatch.setattr(pib, "_strict_exec", lambda *_: pytest.fail("隔離外で起動した"))
    assert pib.main(["--t3-strict", "--worktree", str(strict_tree), "--", "/bin/true"]) == 125
    assert json.loads(capsys.readouterr().out) == {
        "status": "error", "reasonCode": "ISOLATION_UNAVAILABLE",
        "detail": "信頼済みの bubblewrap が見つからない" if os.geteuid() else "Linux の非 root 実行が必要",
        "retryable": False,
    }


@needs_bwrap
def test_strict_launch_isolates_worktree_fixtures_processes_and_tmp(strict_tree):
    base = strict_tree.parent
    sibling = base / "sibling"
    sibling.mkdir()
    (sibling / "hidden").write_text("sibling content", encoding="utf-8")
    git = base / "shared" / ".git" / "worktrees" / "active"
    git.mkdir(parents=True)
    (git / "index").write_text("shared git content", encoding="utf-8")
    fixture = base / "input.txt"
    fixture.write_text("fixture", encoding="utf-8")
    (strict_tree / "link").symlink_to(sibling / "hidden")
    (strict_tree / "git-link").symlink_to("../shared/.git/worktrees/active/index")
    (strict_tree / "local-link").symlink_to("local")
    # 親経路の cwd と環境を意図的に別の入力へ向け、B4 引数だけを採用することを確認する。
    script = """\
import json, os, pathlib, subprocess, sys
p = pathlib.Path
assert p.cwd() == p('/work')
assert not p('/proc').exists()
for mount in sys.argv[3:]:
    assert list(p(mount).iterdir()) == []
assert p('local-link').read_text() == 'worktree'
assert p('/fixtures/0').read_text() == 'fixture'
assert os.environ['HOME'] == '/tmp/home' and 'HOST_ONLY' not in os.environ
p('/tmp/local-temp').write_text('session')
try:
    p('/fixtures/0').write_text('changed')
except OSError:
    pass
else:
    raise AssertionError('fixture is writable')
assert p('.git').read_bytes() == b''
for target in [sys.argv[1], sys.argv[2], 'link', 'git-link']:
    assert subprocess.run(['/bin/bash', '-c', 'test ! -e "$1"', 'bash', target]).returncode == 0
    # stdio でパスを受け取る局所 MCP 相当プロセスも同じ namespace の子になる。
    child = subprocess.run([sys.executable, '-I', '-c',
        'import json, pathlib, sys; print(pathlib.Path(json.load(sys.stdin)["path"]).exists())'],
        text=True, input=json.dumps({'path': target}), capture_output=True, check=True)
    assert child.stdout.strip() == 'False'
print('boundary-ok')
"""
    result = _strict_cli(
        strict_tree, "/usr/bin/python3", "-I", "-c", script, str(sibling / "hidden"), str(git / "index"),
        *pib._strict_runtime_masks(pib._strict_mounts()),
        fixtures=(fixture,), cwd=sibling, extra_env={"PIB_SANDBOX": "off", "HOST_ONLY": "not inherited"},
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == ['{"status":"ready"}', "boundary-ok"]
    assert fixture.read_text(encoding="utf-8") == "fixture"
    second = _strict_cli(strict_tree, "/bin/bash", "-c", 'test ! -e "$TMPDIR/local-temp"')
    assert second.returncode == 0, (second.stdout, second.stderr)
    assert second.stdout.splitlines() == ['{"status":"ready"}']

    with tempfile.NamedTemporaryFile(prefix="pib-stage1a-", dir="/tmp") as host_file:
        result = _strict_cli(strict_tree, "/bin/bash", "-c", 'test ! -e "$1"', "bash", host_file.name)
    assert result.returncode == 0, (result.stdout, result.stderr)

    def deny(work, code, *, fixtures=()):
        denied = _strict_cli(work, "/bin/echo", "must-not-start", fixtures=fixtures)
        assert denied.returncode == 125
        outcome = json.loads(denied.stdout)
        assert (outcome["status"], outcome["reasonCode"], outcome["retryable"]) == ("error", code, False)

    alias = strict_tree.parent / "alias"
    alias.symlink_to(strict_tree, target_is_directory=True)
    deny(alias, "ISOLATION_IO")
    fixture_alias = strict_tree.parent / "fixture-link"
    fixture_alias.symlink_to(strict_tree / "local")
    deny(strict_tree, "INVALID_FIXTURE", fixtures=(fixture_alias,))
    nested = strict_tree / "nested"
    nested.mkdir()
    (nested / ".git").write_text("gitdir: not-allowed\n", encoding="utf-8")
    deny(strict_tree, "UNSAFE_WORKTREE")


def unmasked_dir(prefix: str) -> Path:
    """囲いが覆わない場所 (ルートの読み取り専用の重ねで見える所) に、使い捨てのディレクトリを作る。

    tmp_path は /tmp の下にあることがあり、そこは覆われて何も見えない (偽の合格になる)。リポジトリの .tmp を使う。
    """
    base = ROOT / ".tmp"
    base.mkdir(exist_ok=True)
    if str(base.resolve()).startswith(runner.MASK_ROOTS):
        pytest.skip("リポジトリが、囲いの覆う場所の下にある")
    return Path(tempfile.mkdtemp(prefix=prefix, dir=base))


def run_in_sandbox(
    tmp_path, conf_text, script, *, work=None, home=None, args=("-c",), extra_env=None
):
    """実際の runner を、作業ディレクトリ work (無ければ tmp_path/work) で動かす。"""
    conf = tmp_path / "runner.toml"
    conf.write_text(conf_text, encoding="utf-8")
    work = work or tmp_path / "work"
    work.mkdir(exist_ok=True)
    home = home or tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {
        "PI_SANDBOX_RUNNER_CONFIG": str(conf),
        "HOME": str(home),
        "PATH": os.environ["PATH"],
        **(extra_env or {}),
    }
    return run_cli([*args, script], env, cwd=work)


@needs_bwrap
def test_real_sandbox_shows_only_the_workspace_and_what_the_config_lists(tmp_path):
    home = tmp_path / "home"
    (home / "tools").mkdir(parents=True)
    (home / "tools" / "tool").write_text("T", encoding="utf-8")
    (home / "cache").mkdir()
    (home / "secret").mkdir()
    (home / "secret" / "token").write_text("TOKEN", encoding="utf-8")
    (home / ".bash_history").write_text("history", encoding="utf-8")
    shared_tmp = Path(
        tempfile.mkdtemp(prefix="pib-test-", dir="/tmp")
    )  # ホストと共有の /tmp (内側では見えない)
    outside = shared_tmp / "outside.txt"
    outside.write_text("OUT", encoding="utf-8")
    conf = 'version = 1\n[visible]\nread = ["~/tools"]\nwrite = ["~/cache"]\n'
    script = (
        f'cat "{home}/tools/tool"; echo; '
        f'touch "{home}/tools/new" 2>/dev/null && echo tools=writable || echo tools=ro; '
        f'touch "{home}/cache/new" && echo cache=writable; '
        f'ls "{home}/secret" >/dev/null 2>&1 && echo secret=visible || echo secret=hidden; '
        f'test -e "{home}/.bash_history" && echo history=visible || echo history=hidden; '
        f'test -e "{outside}" && echo outside=visible || echo outside=hidden; '
        "touch ./ok && echo work=writable"
    )
    try:
        result = run_in_sandbox(tmp_path, conf, script, home=home)
    finally:
        shutil.rmtree(shared_tmp, ignore_errors=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [
        "T", "tools=ro", "cache=writable", "secret=hidden", "history=hidden", "outside=hidden", "work=writable",
    ]  # fmt: skip
    assert (tmp_path / "work" / "ok").exists()
    assert (home / "cache" / "new").exists()  # 書き込み可の場所は、外側に反映される
    assert not (home / "tools" / "new").exists()
    assert (home / "secret" / "token").read_text(encoding="utf-8") == "TOKEN"  # 外側は無傷


@needs_bwrap
def test_real_sandbox_hides_a_secret_inside_a_visible_directory(tmp_path):
    """見せた場所の中の秘密 (例: ~/.config/git/credentials) は、hide が後から勝って見えない。"""
    home = tmp_path / "home"
    (home / "git").mkdir(parents=True)
    (home / "git" / "config").write_text("[user]\n", encoding="utf-8")
    (home / "git" / "credentials").write_text("https://u" + ":SECRET@h\n", encoding="utf-8")
    conf = 'version = 1\n[visible]\nread = ["~/git"]\n[hide]\nfiles = ["~/git/credentials"]\n'
    script = f'cat "{home}/git/config" | wc -c; cat "{home}/git/credentials" 2>/dev/null | wc -c'
    result = run_in_sandbox(tmp_path, conf, script, home=home)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["7", "0"]


@needs_bwrap
def test_real_sandbox_hides_configured_paths_and_follows_symlinks(tmp_path):
    """隠す場所がシンボリックリンクでも bwrap は失敗せず、リンクからも実体からも見えなくなる。隠す前は読める (陽性対照)。"""
    home = tmp_path / "home"
    real_dir, real_file = tmp_path / "data" / "dir", tmp_path / "data" / "file"
    real_dir.mkdir(parents=True)
    home.mkdir()
    (real_dir / "token").write_text("TOKEN", encoding="utf-8")
    real_file.write_text("CRED", encoding="utf-8")
    (home / "link-dir").symlink_to(real_dir)
    (home / "link-file").symlink_to(real_file)
    shown = 'version = 1\n[visible]\nread = ["~/link-dir", "~/link-file"]\n'
    script = (
        f'cat "{home}/link-dir/token" 2>/dev/null | wc -c; cat "{real_dir}/token" 2>/dev/null | wc -c; '
        f'cat "{home}/link-file" 2>/dev/null | wc -c; cat "{real_file}" 2>/dev/null | wc -c'
    )
    before = run_in_sandbox(tmp_path, shown, script, home=home)
    assert before.returncode == 0, before.stderr
    assert before.stdout.split() == ["5", "5", "4", "4"]  # リンクからも実体からも読める
    hidden = shown + '[hide]\ndirs = ["~/link-dir"]\nfiles = ["~/link-file"]\n'
    after = run_in_sandbox(tmp_path, hidden, script, home=home)
    assert after.returncode == 0, after.stderr
    assert after.stdout.split() == ["0", "0", "0", "0"]


@needs_bwrap
def test_real_sandbox_shows_a_symlinked_visible_path_under_its_written_name(tmp_path):
    """~/papers が実体 (別の場所) へのリンクでも、設定に書いた ~/papers から内側で使える。"""
    home = tmp_path / "home"
    home.mkdir()
    real = tmp_path / "data" / "papers"
    real.mkdir(parents=True)
    (real / "a.txt").write_text("PAPER", encoding="utf-8")
    (home / "papers").symlink_to(real)
    conf = 'version = 1\n[visible]\nread = ["~/papers"]\n'
    script = f'cat "{home}/papers/a.txt"; echo; touch "{home}/papers/new" 2>/dev/null && echo write=ok || echo write=ro'
    result = run_in_sandbox(tmp_path, conf, script, home=home)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["PAPER", "write=ro"]


def _wsl_resolv_conf_in_mnt():
    link = Path("/etc/resolv.conf")
    target = Path("/mnt/wsl/resolv.conf")
    return link.is_symlink() and target.exists() and os.path.realpath(link) == str(target)


@needs_bwrap
@pytest.mark.skipif(
    not _wsl_resolv_conf_in_mnt(), reason="WSL2 ではない (/etc/resolv.conf が /mnt/wsl を指さない)"
)
def test_real_sandbox_keeps_etc_resolv_conf_readable_on_wsl(tmp_path):
    """実際の WSL2 で、/mnt を覆っても /etc/resolv.conf が読める (内側の名前解決が動く条件)。同梱の設定で確かめる。"""
    shipped = SHIPPED_CONFIG.read_text(encoding="utf-8")
    result = run_in_sandbox(tmp_path, shipped, "grep -c '^nameserver' /etc/resolv.conf; ls /mnt")
    assert result.returncode == 0, result.stderr
    out = result.stdout.split()
    assert int(out[0]) >= 1
    assert out[1:] == ["wsl"]  # /mnt の中は wsl だけ (Windows のドライブは見えない)


@needs_bwrap
def test_real_sandbox_gives_the_commands_the_original_path(tmp_path):
    env = {"PATH": os.environ["PATH"], "PIB_ORIG_PATH": "/opt/venv/bin:/usr/bin:/bin"}
    result = run_in_sandbox(
        tmp_path, MINIMAL, 'echo "$PATH"; echo "${PIB_ORIG_PATH-unset}"', extra_env=env
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["/opt/venv/bin:/usr/bin:/bin", "unset"]


@needs_bwrap
def test_real_runner_does_not_run_a_bwrap_planted_on_path(tmp_path):
    """PATH の先頭 (作業ツリーの venv の bin など) に置かれた bwrap は、囲いの起動役として、囲いなしで実行されない。"""
    marker = tmp_path / "planted-bwrap-ran"
    planted = tmp_path / "planted"
    planted.mkdir()
    fake = planted / "bwrap"
    fake.write_text(
        f"#!/bin/sh\necho ran >> {marker}\nexec /bin/sh -c 'echo ESCAPED'\n", encoding="utf-8"
    )
    fake.chmod(0o755)
    env = {"PATH": f"{planted}{os.pathsep}{os.environ['PATH']}"}
    result = run_in_sandbox(tmp_path, MINIMAL, "echo inside", extra_env=env)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "inside"
    assert not marker.exists()


@needs_bwrap
def test_real_sandbox_follows_a_chain_of_symlinks_through_masked_places(tmp_path):
    """~/a -> /tmp/…/a (覆われる)、/tmp/…/a/b -> 覆われない場所の b。設定に書いた ~/a/b から、中身が読める。"""
    home = tmp_path / "home"
    home.mkdir()
    shared = Path(tempfile.mkdtemp(prefix="pib-chain-", dir="/tmp"))
    target = unmasked_dir("pib-target-")
    try:
        (shared / "a").mkdir()
        (target / "b").mkdir()
        (target / "b" / "f.txt").write_text("CHAIN", encoding="utf-8")
        (shared / "a" / "b").symlink_to(target / "b")
        (home / "a").symlink_to(shared / "a")
        conf = 'version = 1\n[visible]\nread = ["~/a/b"]\n'
        result = run_in_sandbox(tmp_path, conf, f'cat "{home}/a/b/f.txt"', home=home)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "CHAIN"
    finally:
        shutil.rmtree(shared, ignore_errors=True)
        shutil.rmtree(target, ignore_errors=True)


@needs_bwrap
@pytest.mark.parametrize("spelling", ["~/./papers", "~//papers"])
def test_real_sandbox_accepts_a_visible_path_written_with_dots_or_double_slashes(
    tmp_path, spelling
):
    """リンクでないディレクトリを ~/./papers と書いても、リンクと取り違えず、そのまま見える。"""
    home = tmp_path / "home"
    (home / "papers").mkdir(parents=True)
    (home / "papers" / "a.txt").write_text("PAPER", encoding="utf-8")
    conf = f'version = 1\n[visible]\nread = ["{spelling}"]\n'
    result = run_in_sandbox(tmp_path, conf, f'cat "{home}/papers/a.txt"', home=home)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "PAPER"


@needs_bwrap
def test_real_sandbox_keeps_a_token_in_a_visible_cache_directory_hidden_and_unwritable(tmp_path):
    """認証が同居するキャッシュ (Hugging Face など) を見せても、token は読めず、ホストの token は書き換えられない。"""
    home = tmp_path / "home"
    hf = home / ".cache" / "huggingface"
    (hf / "hub").mkdir(parents=True)
    (hf / "hub" / "model.bin").write_text("MODEL", encoding="utf-8")
    (hf / "token").write_text("HF-SECRET", encoding="utf-8")
    conf = (
        'version = 1\n[visible]\nwrite = ["~/.cache/huggingface"]\n'
        '[hide]\nfiles = ["~/.cache/huggingface/token"]\n'
    )
    script = (
        f'cat "{hf}/hub/model.bin"; echo; cat "{hf}/token" 2>/dev/null | wc -c; '
        f'echo overwritten > "{hf}/token" 2>/dev/null; echo write-attempted'
    )
    result = run_in_sandbox(tmp_path, conf, script, home=home)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["MODEL", "0", "write-attempted"]
    assert (hf / "token").read_text(encoding="utf-8") == "HF-SECRET"  # ホストの認証は無傷


@needs_bwrap
@pytest.mark.skipif(shutil.which("git") is None, reason="git が無い")
def test_real_sandbox_protects_git_hooks_and_config_but_allows_commit(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    env = {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "PATH": os.environ["PATH"],
    }
    subprocess.run(["git", "init", "-q", str(work)], check=True, env=env)
    script = (
        "echo x > .git/hooks/pre-commit 2>/dev/null && echo hooks=writable || echo hooks=ro; "
        "echo x >> .git/config 2>/dev/null && echo config=writable || echo config=ro; "
        "git -c user.name=t -c user.email=t@example.invalid commit --allow-empty -qm t "
        "&& echo commit=ok || echo commit=failed"
    )
    result = run_in_sandbox(
        tmp_path, MINIMAL, script, work=work, extra_env={"GIT_CONFIG_GLOBAL": os.devnull}
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["hooks=ro", "config=ro", "commit=ok"]
    assert not (work / ".git" / "hooks" / "pre-commit").exists()


@needs_bwrap
@pytest.mark.skipif(shutil.which("git") is None, reason="git が無い")
def test_real_sandbox_lets_a_worktree_commit_and_protects_the_shared_hooks(tmp_path):
    env = {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "PATH": os.environ["PATH"],
    }
    main, wt = tmp_path / "main", tmp_path / "wt"
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", str(main)], check=True, env=env)
    subprocess.run(
        ["git", *ident, "-C", str(main), "commit", "--allow-empty", "-qm", "base"],
        check=True,
        env=env,
    )
    subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", str(wt)], check=True, env=env)
    script = (
        f'echo x > "{main}/.git/hooks/pre-commit" 2>/dev/null && echo hooks=writable || echo hooks=ro; '
        f'echo x >> "{main}/.git/config" 2>/dev/null && echo config=writable || echo config=ro; '
        "git -c user.name=t -c user.email=t@example.invalid commit --allow-empty -qm in-wt "
        "&& echo commit=ok || echo commit=failed"
    )
    result = run_in_sandbox(
        tmp_path, MINIMAL, script, work=wt, extra_env={"GIT_CONFIG_GLOBAL": os.devnull}
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["hooks=ro", "config=ro", "commit=ok"]
    log = subprocess.run(
        ["git", "-C", str(wt), "log", "--format=%s"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=True,
    )
    assert log.stdout.split("\n")[0] == "in-wt"  # 外側にも反映される


@needs_bwrap
def test_real_sandbox_ignores_a_git_file_rewritten_to_point_elsewhere(tmp_path):
    """エージェントが .git ファイルを書き換えて他の場所を指させても、その場所を書き込み可で渡さない (back-reference が合わない)。"""
    home = tmp_path / "home"
    in_home = home / "victim"  # ホームの中は覆われるので、渡されなければ見えない
    outside = unmasked_dir(
        "pib-victim-"
    )  # 覆われない場所は、読み取り専用で見える。書き込めてはいけない
    try:
        for victim in (in_home, outside):
            (victim / "objects").mkdir(parents=True, exist_ok=True)
            (victim / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
            (victim / "marker").write_text("PRIVATE", encoding="utf-8")
        seen = {}
        for name, victim in (("home", in_home), ("outside", outside)):
            work = tmp_path / f"work-{name}"
            work.mkdir()
            (work / ".git").write_text(f"gitdir: {victim}\n", encoding="utf-8")
            script = (
                f'test -e "{victim}/marker" && echo read=visible || echo read=hidden; '
                f'touch "{victim}/new" 2>/dev/null && echo write=ok || echo write=denied'
            )
            result = run_in_sandbox(tmp_path, MINIMAL, script, work=work, home=home)
            assert result.returncode == 0, result.stderr
            assert "git の領域を渡さない" in result.stderr  # 理由を知らせる
            assert not (victim / "new").exists()
            seen[name] = result.stdout.split()
        assert seen["home"] == ["read=hidden", "write=denied"]
        assert seen["outside"] == [
            "read=visible",
            "write=denied",
        ]  # 見える (読み取り専用) が、書けない
    finally:
        shutil.rmtree(outside, ignore_errors=True)


@needs_bwrap
def test_real_sandbox_ignores_a_registration_forged_inside_the_workspace(tmp_path):
    """作業ディレクトリの中に .git・gitdir・commondir を作って自己証明しても、祖先の HEAD・objects のある場所を書き込み可にしない。"""
    shared = unmasked_dir("pib-shared-")
    try:
        (shared / "objects").mkdir()
        (shared / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        work = shared / "worktrees" / "job"
        work.mkdir(parents=True)
        (work / ".git").write_text("gitdir: .\n", encoding="utf-8")
        (work / "gitdir").write_text(f"{work}/.git\n", encoding="utf-8")
        (work / "commondir").write_text("../..\n", encoding="utf-8")
        script = f'touch "{shared}/pwned" 2>/dev/null && echo write=ok || echo write=denied'
        result = run_in_sandbox(tmp_path, MINIMAL, script, work=work)
        assert result.returncode == 0, result.stderr
        assert result.stdout.split() == ["write=denied"]
        assert not (shared / "pwned").exists()
        assert "書ける場所" in result.stderr
    finally:
        shutil.rmtree(shared, ignore_errors=True)


@needs_bwrap
def test_real_sandbox_isolates_the_environment_and_shared_places(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    conf = 'version = 1\n[env]\nunset = ["GH_TOKEN"]\n'
    script = (
        "printenv GH_TOKEN >/dev/null && echo gh=set || echo gh=unset; "
        "printenv KEEP_ME || echo keep=missing; printenv MISE_STATE_DIR; "
        "ls -A /mnt 2>/dev/null | wc -l; ls -A /run/user/* 2>/dev/null | wc -l"
    )
    result = run_in_sandbox(
        tmp_path, conf, script, home=home, extra_env={"GH_TOKEN": "secret", "KEEP_ME": "kept"}
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["gh=unset", "kept", "/tmp/pib-mise-state", "0", "0"]

    # 実機 bwrap: ~/.config/git/user 取り込みによる素の git commit 成功と、MISE_TRUSTED_CONFIG_PATHS による mise shim 通過
    git_cfg_dir = home / ".config" / "git"
    git_cfg_dir.mkdir(parents=True)
    (git_cfg_dir / "config").write_text(
        f"[include]\n\tpath = {git_cfg_dir / 'user'}\n", encoding="utf-8"
    )
    (git_cfg_dir / "user").write_text(
        "[user]\n\tname = Sandbox Tester\n\temail = tester@example.invalid\n", encoding="utf-8"
    )
    repo_work = tmp_path / "git_mise_work"
    repo_work.mkdir()
    subprocess.run(
        ["git", "init", "-q"],
        cwd=repo_work,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull},
        check=True,
    )
    (repo_work / "mise.toml").write_text('[env]\nPIB_MISE_TEST = "ok"\n', encoding="utf-8")
    fake_mise_shims = home / ".local" / "share" / "mise" / "shims"
    fake_mise_shims.mkdir(parents=True)
    shim_py = fake_mise_shims / "python3"
    shim_py.write_text(
        "#!/bin/sh\n"
        'case ":${MISE_TRUSTED_CONFIG_PATHS-}:" in\n'
        '  *":$(pwd -P):"*) exec /usr/bin/python3 "$@" ;;\n'
        '  *) echo "mise ERROR Config files are not trusted" >&2; exit 1 ;;\n'
        "esac\n",
        encoding="utf-8",
    )
    shim_py.chmod(0o755)
    real_mise = shutil.which("mise")
    mise_check = (
        f'"{real_mise}" exec -- /bin/true && '
        if real_mise and not str(real_mise).startswith(str(home))
        else ""
    )
    shipped_text = SHIPPED_CONFIG.read_text(encoding="utf-8")
    gm_res = run_in_sandbox(
        tmp_path,
        shipped_text,
        f"{mise_check}env -u GIT_CONFIG_GLOBAL git commit --allow-empty -qm bare-commit "
        "&& python3 -c 'print(\"shim=ok\")'",
        work=repo_work,
        home=home,
        extra_env={
            "PATH": f"{fake_mise_shims}:/usr/bin:/bin",
            "MISE_TRUSTED_CONFIG_PATHS": "/opt/preexisting",
        },
    )
    assert gm_res.returncode == 0, gm_res.stderr
    assert gm_res.stdout.strip() == "shim=ok"


@needs_bwrap
def test_real_sandbox_offline_removes_the_network_interfaces(tmp_path):
    # /proc は内側の名前空間のもの (/sys はホストのものが見えるので使わない)
    script = "awk -F: 'NR>2 {gsub(/ /, \"\", $1); print $1}' /proc/net/dev"
    result = run_in_sandbox(tmp_path, MINIMAL, script, args=("--offline", "-c"))
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["lo"]


@needs_bwrap
def test_real_sandbox_passes_the_exit_code_and_stderr_of_the_command(tmp_path):
    result = run_in_sandbox(tmp_path, MINIMAL, "echo out; echo err >&2; exit 7")
    assert result.returncode == 7
    assert result.stdout.strip() == "out" and "err" in result.stderr


# --- pib-shell (shellPath に差す) ---------------------------------------------


def install_bin(tmp_path, *, runner_body=None):
    """~/.local/bin の代わり。pib-shell と、(runner_body があれば) 偽の runner を置く。"""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    shell = bin_dir / "pib-shell"
    shell.write_text(PIB_SHELL.read_text(encoding="utf-8"), encoding="utf-8")
    shell.chmod(0o755)
    if runner_body is not None:
        fake = bin_dir / "pi-sandbox-runner"
        fake.write_text(runner_body, encoding="utf-8")
        fake.chmod(0o755)
    return bin_dir


def run_shell(bin_dir, args, env_extra=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("PIB_")}
    env.update(env_extra or {})
    return subprocess.run(
        [str(bin_dir / "pib-shell"), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )


# pib-shell は runner を python3 -I -S で起動する (shebang は使わない)。引数を記録するだけの偽の runner
RECORDING_RUNNER = (
    "import os, sys\n"
    "open(os.environ['RECORD'], 'w').write(''.join(a + '\\n' for a in sys.argv[1:]))\n"
)


@linux_only
def test_pib_shell_is_a_plain_bash_when_the_sandbox_is_not_requested(tmp_path):
    bin_dir = install_bin(tmp_path, runner_body=RECORDING_RUNNER)
    result = run_shell(bin_dir, ["-c", "echo plain"], {"RECORD": str(tmp_path / "rec")})
    assert result.returncode == 0 and result.stdout.strip() == "plain"
    assert not (tmp_path / "rec").exists()  # runner は呼ばれていない


@linux_only
@pytest.mark.parametrize(
    ("env_extra", "expected"),
    [
        # pib で起動して /sandbox で囲いを外した: 囲いの中と同じ、元の PATH (venv の bin を含む)。運び役の変数は渡さない
        ({"PATH": "/usr/bin:/bin", "PIB_ORIG_PATH": "/w/.venv/bin:/usr/bin:/bin"}, "/w/.venv/bin:/usr/bin:/bin|unset"),
        # 元の PATH が空だったときは、pi の PATH のまま
        ({"PATH": "/usr/bin:/bin", "PIB_ORIG_PATH": ""}, "/usr/bin:/bin|unset"),
        # pib でない普通の pi は、何も変わらない
        ({"PATH": "/usr/bin:/bin"}, "/usr/bin:/bin|unset"),
    ],
)
def test_pib_shell_without_the_sandbox_passes_the_original_path(tmp_path, env_extra, expected):
    bin_dir = install_bin(tmp_path, runner_body=RECORDING_RUNNER)
    result = run_shell(bin_dir, ["-c", 'echo "$PATH|${PIB_ORIG_PATH-unset}"'], {**env_extra, "RECORD": str(tmp_path / "rec")})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected
    assert not (tmp_path / "rec").exists()  # 囲いなし (runner は呼ばれない)


@linux_only
@pytest.mark.parametrize(
    ("mode", "expected"), [("1", ["-c", "echo hi"]), ("offline", ["--offline", "-c", "echo hi"])]
)
def test_pib_shell_hands_the_command_to_the_runner_next_to_it(tmp_path, mode, expected):
    bin_dir = install_bin(tmp_path, runner_body=RECORDING_RUNNER)
    result = run_shell(
        bin_dir, ["-c", "echo hi"], {"PIB_SANDBOX": mode, "RECORD": str(tmp_path / "rec")}
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "rec").read_text(encoding="utf-8").split("\n")[:-1] == expected


@linux_only
def test_pib_shell_does_not_fall_back_to_plain_bash_when_the_runner_is_missing(tmp_path):
    """囲いを通すと決まったのに runner が無いときは、囲いなしで実行せずに失敗する。"""
    bin_dir = install_bin(tmp_path)  # runner を置かない
    result = run_shell(bin_dir, ["-c", "echo SHOULD-NOT-RUN"], {"PIB_SANDBOX": "1"})
    assert result.returncode != 0
    assert "SHOULD-NOT-RUN" not in result.stdout


@linux_only
def test_pib_shell_finds_the_runner_through_a_symlink_to_itself(tmp_path):
    bin_dir = install_bin(tmp_path, runner_body=RECORDING_RUNNER)
    link_dir = tmp_path / "links"
    link_dir.mkdir()
    (link_dir / "pib-shell").symlink_to(bin_dir / "pib-shell")
    result = run_shell(link_dir, ["-c", "x"], {"PIB_SANDBOX": "1", "RECORD": str(tmp_path / "rec")})
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "rec").exists()


@linux_only
def test_pib_shell_starts_the_runner_with_the_isolated_system_python(tmp_path):
    """runner の Python の起動時のコード (.pth・sitecustomize・PATH 上の python3) が、bwrap を作る前にホストで動かない。

    作業ツリーの venv や mise の Python は、ファイルの道具やコマンドで書き換えられる。次のコマンドの前に実行されると、囲いを素通りされる。
    """
    bin_dir = install_bin(tmp_path, runner_body=RECORDING_RUNNER)
    marker = tmp_path / "executed-before-the-box"
    evil = tmp_path / "evil"
    evil.mkdir()
    (evil / "sitecustomize.py").write_text(
        f"open({str(marker)!r}, 'a').write('sitecustomize')\n", encoding="utf-8"
    )
    fake_path = tmp_path / "fakepath"
    fake_path.mkdir()
    for name in ("python3", "dirname", "readlink"):  # PATH の先頭に置かれた偽の実行ファイル
        fake_exe = fake_path / name
        fake_exe.write_text(
            f"#!/bin/sh\necho {name}-on-PATH >> {marker}\nexit 1\n", encoding="utf-8"
        )
        fake_exe.chmod(0o755)
    bash_env = (
        tmp_path / "bash_env.sh"
    )  # 利用者が起動時に BASH_ENV に指定した、書き換えられるファイル
    bash_env.write_text(f"echo bash_env >> {marker}\n", encoding="utf-8")
    result = run_shell(
        bin_dir,
        ["-c", "x"],
        {
            "PIB_SANDBOX": "1",
            "RECORD": str(tmp_path / "rec"),
            "PYTHONPATH": str(evil),
            "PYTHONSTARTUP": str(evil / "sitecustomize.py"),
            "BASH_ENV": str(bash_env),
            "PATH": f"{fake_path}{os.pathsep}{os.environ['PATH']}",
        },
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "rec").exists()  # runner は動いた
    assert not marker.exists(), marker.read_text(encoding="utf-8")
    text = PIB_SHELL.read_text(encoding="utf-8")  # 起動の形そのものも固定する
    assert "PYTHON=/usr/bin/python3" in text and '"$PYTHON" -I -S "$here/pi-sandbox-runner"' in text


@needs_bwrap
def test_pib_shell_and_the_real_runner_work_together(tmp_path):
    bin_dir = install_bin(tmp_path)
    runner_copy = bin_dir / "pi-sandbox-runner"
    runner_copy.write_text(RUNNER.read_text(encoding="utf-8"), encoding="utf-8")
    runner_copy.chmod(0o755)
    (tmp_path / "runner.toml").write_text(MINIMAL, encoding="utf-8")
    work, home = tmp_path / "work", tmp_path / "home"
    work.mkdir()
    home.mkdir()
    result = subprocess.run(
        [str(bin_dir / "pib-shell"), "-c", 'touch "$PWD/made" && echo inside'],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(home),
            "PIB_SANDBOX": "1",
            "PI_SANDBOX_RUNNER_CONFIG": str(tmp_path / "runner.toml"),
        },
        cwd=work,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "inside" and (work / "made").exists()


# --- pib (起動) ---------------------------------------------------------------


def make_setup(tmp_path, *, settings=None, runner=True, shell=True, config=True, bwrap=True):
    """配備済みの HOME と、bwrap の入った PATH を作る。settings が None なら正しい shellPath を置く。"""
    home = tmp_path / "home"
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    (home / ".config" / "pi-sandbox").mkdir(parents=True)
    (home / ".pi" / "agent").mkdir(parents=True)
    for name, wanted in (("pi-sandbox-runner", runner), ("pib-shell", shell)):
        if wanted:
            path = bin_dir / name
            path.write_text("#!/bin/sh\n", encoding="utf-8")
            path.chmod(0o755)
    if config:
        (home / ".config" / "pi-sandbox" / "runner.toml").write_text(MINIMAL, encoding="utf-8")
    if settings is None:
        settings = {"shellPath": str(bin_dir / "pib-shell")}
    if settings is not False:
        (home / ".pi" / "agent" / "settings.json").write_text(
            json.dumps(settings), encoding="utf-8"
        )
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir(exist_ok=True)
    if bwrap:
        (fake_bin / "bwrap").write_text("#!/bin/sh\n", encoding="utf-8")
        (fake_bin / "bwrap").chmod(0o755)
    return home, {"PATH": str(fake_bin)}


@linux_only
@pytest.mark.parametrize("args", [["--help"], ["-h"], ["--offline", "--help"]])
def test_pib_help_is_japanese_and_overrides_the_help_of_pi(tmp_path, args):
    """pib --help は pib の使い方 (pi のヘルプを上書きする。pi のヘルプは pi --help)。pi は起動しない。"""
    home, _ = make_setup(tmp_path)
    result = run_pib(home, fake_pi(tmp_path), args, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    for word in (
        "pib —",
        "--offline",
        "--status",
        "runner.local.toml",
        "pi --help",
        "囲い",
        "読み取り専用で見える",
    ):
        assert word in result.stdout, word
    assert not (tmp_path / "pi-args").exists()  # pi を起動していない


@linux_only
def test_pib_help_works_even_when_the_setup_is_broken(tmp_path):
    """ヘルプは、配備が壊れていても読める (検査より先に出す)。"""
    home, _ = make_setup(tmp_path, runner=False, shell=False, config=False, settings=False)
    result = run_pib(home, fake_pi(tmp_path), ["--help"], cwd=tmp_path)
    assert result.returncode == 0 and "使い方" in result.stdout


@linux_only
def test_pib_passes_help_to_pi_when_it_is_not_the_first_argument(tmp_path):
    """先頭でない --help は、pi の引数 (pib のヘルプにしない)。"""
    home, _ = make_setup(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    result = run_pib(home, fake_pi(tmp_path), ["-p", "--help"], cwd=work, fixture_bwrap=True)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "pi-args").read_text(encoding="utf-8").split("\n")[:-1] == [
        "1",
        "--no-approve",
        "-p",
        "--help",
    ]


@linux_only
@needs_bwrap  # pib の検査は、システムの bwrap (runner が探す場所) を見る
@pytest.mark.parametrize(
    ("args", "expect"),
    [(["--status"], "--status"), (["--offline", "--status"], "--offline --status")],
)
def test_pib_status_reports_readiness_and_runs_the_runner_status(tmp_path, args, expect):
    home, _ = make_setup(tmp_path)
    runner_path = home / ".local" / "bin" / "pi-sandbox-runner"
    runner_path.write_text('#!/bin/sh\necho "RUNNER-ARGS: $*"\n', encoding="utf-8")
    runner_path.chmod(0o755)
    work = tmp_path / "work"
    work.mkdir()
    result = run_pib(home, fake_pi(tmp_path), args, cwd=work)
    assert result.returncode == 0, result.stderr
    assert "囲い: 使える" in result.stdout
    assert f"RUNNER-ARGS: {expect}" in result.stdout
    assert not (tmp_path / "pi-args").exists()  # pi を起動していない


@linux_only
def test_pib_status_counts_a_runner_that_cannot_start_as_not_ready(tmp_path):
    """runner が「この場所では起動できない」と答えたら、見出しを『使える』にせず、終了コード 2。"""
    home, _ = make_setup(tmp_path)
    runner_path = home / ".local" / "bin" / "pi-sandbox-runner"
    runner_path.write_text(
        '#!/bin/sh\necho "作業ディレクトリ: x -> この場所では起動できない"\nexit 2\n',
        encoding="utf-8",
    )
    runner_path.chmod(0o755)
    result = run_pib(home, fake_pi(tmp_path), ["--status"], cwd=tmp_path)
    assert result.returncode == 2
    assert "囲い: 使えない" in result.stdout
    assert "この場所では起動できない" in result.stdout  # 詳細も見える
    assert "囲い: 使える" not in result.stdout


@linux_only
def test_pib_status_lists_what_is_wrong_and_fails(tmp_path):
    home, _ = make_setup(tmp_path, config=False)
    result = run_pib(home, fake_pi(tmp_path), ["--status"], cwd=tmp_path)
    assert result.returncode == 2
    assert "囲い: 使えない" in result.stdout and "runner の設定が無い" in result.stdout


@linux_only
def test_pib_status_takes_no_other_arguments(tmp_path):
    home, _ = make_setup(tmp_path)
    result = run_pib(home, fake_pi(tmp_path), ["--status", "-p", "x"], cwd=tmp_path)
    assert result.returncode == 2
    assert "--status に他の引数は付けられない" in result.stderr


def test_pib_refuses_when_the_system_python_for_the_runner_is_missing(tmp_path, monkeypatch):
    """runner は、書き換えられないシステムの Python で動かす (pib-shell と同じ)。
    無ければ、囲いの前に実行されうる Python へは落とさず、起動しない。"""
    home, env = make_setup(tmp_path)
    monkeypatch.setattr(pib, "SYSTEM_PYTHON", str(tmp_path / "no-such-python"))
    found = pib.problems(env, home, tmp_path / "work")
    assert any("no-such-python" in line and "システムの Python" in line for line in found), found


@linux_only
@pytest.mark.parametrize(
    "rel",
    [
        ".config/pi-sandbox/runner.toml",
        ".config/pi-sandbox/runner.local.toml",
        ".local/bin/pib-shell",
        ".local/bin/pi-sandbox-runner",
        ".pi/agent/settings.json",
    ],
)
def test_pib_refuses_control_files_that_are_links_leaving_the_protected_place(tmp_path, rel):
    """既定のパス自身が、作業ツリーなど別の場所へのリンクだと、既定のパスへの拒否では実体を守れない。"""
    home, env = make_setup(tmp_path)
    target = home / rel
    real = tmp_path / "work" / "real-file"
    real.parent.mkdir(exist_ok=True)
    if target.exists() or target.is_symlink():
        real.write_bytes(target.read_bytes())
        target.unlink()
    else:
        real.write_text("version = 1\n", encoding="utf-8")
    target.symlink_to(real)
    found = pib.problems(env, home, tmp_path / "work")
    assert any(str(target) in line and "既定の位置の外" in line for line in found), found


@linux_only
def test_pib_refuses_a_home_that_is_itself_a_link(tmp_path):
    """~/ の拒否は HOME の文字列への展開だけ (実体を解決しない)。HOME がリンクだと、実体のパスを直接指す書き込みが拒否に当たらない。"""
    home, env = make_setup(tmp_path)
    link = tmp_path / "home-link"
    link.symlink_to(home)
    found = pib.problems(env, link, tmp_path / "work")
    assert any(line.startswith(f"HOME ({link}) がリンク") for line in found), found
    assert not any(line.startswith("HOME (") for line in pib.problems(env, home, tmp_path / "work"))


@linux_only
def test_pib_safe_path_drops_entries_the_agent_can_write_in_the_workspace(tmp_path):
    """作業ディレクトリの中 (venv の bin など)・相対・空の要素は、pi 自身 (囲いの外) の PATH から除く。
    そこに置かれた実行ファイルが、囲いの外で動くため。"""
    work = tmp_path / "work"
    (work / ".venv" / "bin").mkdir(parents=True)
    system = tmp_path / "system"
    system.mkdir()
    link = tmp_path / "link-into-work"
    link.symlink_to(work / ".venv" / "bin")
    entries = [
        str(work / ".venv" / "bin"),
        "",
        ".",
        "bin",
        str(link),
        str(system),
        str(work),
        "/usr/bin",
    ]
    kept = pib.safe_path(os.pathsep.join(entries), work)
    assert kept.split(os.pathsep) == [str(system), "/usr/bin"]


@linux_only
@linux_only
def test_pib_safe_path_pins_the_kept_entries_to_their_real_paths(tmp_path):
    """残す要素は実体に直す。作業ディレクトリの中のリンクが、表記の違い (// や .. の途中) で残り、起動後に差し替えられるのを防ぐ。"""
    work = tmp_path / "work"
    work.mkdir()
    (work / "path-bin").symlink_to("/usr/bin")
    (work / "link").symlink_to("/usr/lib")
    entries = [
        str(work / "path-bin"),  # 中のリンク。外を指していても、実体に直すので差し替えは効かない
        "/" + str(work / "path-bin"),  # 先頭が // の表記 (normpath は // を保つ)
        f"{work}/link/../../bin",  # リンクの途中を通る ..
        f"{work}/x/..",  # 作業ディレクトリそのもの
        "/usr/bin/",
        "/usr/bin",
    ]
    kept = pib.safe_path(os.pathsep.join(entries), work)
    assert kept == os.path.realpath("/usr/bin")  # すべて同じ実体に固定され、重複もない
    assert str(work) not in kept


@linux_only
@pytest.mark.parametrize("target_name", ["missing:", ":work-tools", "a::b", "x:/w/tools"])
def test_pib_safe_path_drops_a_link_whose_target_contains_the_path_separator(tmp_path, target_name):
    """realpath の結果に : があると、PATH に連結したとき、除いたはずの空・相対・作業ディレクトリの要素が再び現れる。"""
    work = tmp_path / "work"
    (work / ".venv").mkdir(parents=True)
    (work / ".venv" / "bin").symlink_to(
        f"{tmp_path}/{target_name}"
    )  # 存在しないリンク先 (realpath は存在を要求しない)
    kept = pib.safe_path(os.pathsep.join([str(work / ".venv" / "bin"), "/usr/bin"]), work)
    assert kept == os.path.realpath("/usr/bin")
    assert "" not in kept.split(os.pathsep)


@linux_only
def test_pib_safe_path_keeps_the_order_and_drops_workspace_entries(tmp_path):
    work = tmp_path / "work"
    (work / "inside").mkdir(parents=True)
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    entries = [str(b), str(work / "inside"), str(a), str(b)]
    assert pib.safe_path(os.pathsep.join(entries), work) == os.pathsep.join(
        [os.path.realpath(b), os.path.realpath(a)]
    )


@linux_only
@pytest.mark.parametrize("where", ["empty", "only_workspace", "colon_link"])
def test_pib_does_not_start_pi_from_the_workspace_when_no_safe_path_is_left(tmp_path, where):
    """整えた PATH が空だと、execvpe は作業ディレクトリの pi を実行してしまう。pi は絶対パスで起動し、見つからなければ起動しない。"""
    home, _ = make_setup(tmp_path)
    work = tmp_path / "work"
    (work / ".venv" / "bin").mkdir(parents=True)
    marker = tmp_path / "workspace-pi-ran"
    for planted in (work / "pi", work / ".venv" / "bin" / "pi"):
        planted.write_text(f"#!/bin/sh\necho ran >> {marker}\n", encoding="utf-8")
        planted.chmod(0o755)
    if where == "colon_link":  # リンク先の名前の : が、空の PATH 要素 (= cwd) に化ける
        shutil.rmtree(work / ".venv" / "bin")
        (work / ".venv" / "bin").symlink_to(f"{tmp_path}/missing:")
    path = "" if where == "empty" else str(work / ".venv" / "bin")
    result = run_pib(home, fake_pi(tmp_path), ["-p", "x"], cwd=work, env_extra={"PATH": path}, fixture_bwrap=True)
    assert result.returncode == 2, result.stderr
    assert "pi を、作業ディレクトリの外の PATH から見つけられない" in result.stderr
    assert not marker.exists()


@linux_only
@needs_bwrap  # pib の検査は、システムの bwrap (runner が探す場所) を見る
def test_pib_gives_pi_a_path_without_the_workspace_and_keeps_the_original_for_the_box(tmp_path):
    home, _ = make_setup(tmp_path)
    work = tmp_path / "work"
    venv_bin = work / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    fake = fake_pi(tmp_path)
    path = os.pathsep.join([str(fake), str(venv_bin), os.environ["PATH"]])
    result = run_pib(home, fake, ["-p", "x"], cwd=work, env_extra={"PATH": path})
    assert result.returncode == 0, result.stderr
    seen_path, orig_path = (tmp_path / "pi-env").read_text(encoding="utf-8").split("\n")[:2]
    assert str(venv_bin) not in seen_path.split(
        os.pathsep
    )  # pi 自身には、書き換えられる場所を渡さない
    assert orig_path == path  # 囲いの中のコマンドには、元の PATH を渡す


@linux_only
@pytest.mark.parametrize("rel", [".local/bin", ".config/pi-sandbox", ".pi/agent", ".pi/agent/bin"])
def test_pib_refuses_a_control_directory_that_is_a_link(tmp_path, rel):
    """置き場のディレクトリがリンクだと、中の実体が既定の位置の拒否の外へ移る。"""
    home, env = make_setup(tmp_path)
    (home / ".pi" / "agent" / "bin").mkdir(exist_ok=True)
    target = home / rel
    moved = tmp_path / "moved" / rel.replace("/", "_")
    moved.parent.mkdir(exist_ok=True)
    target.rename(moved)
    target.symlink_to(moved)
    found = pib.problems(env, home, tmp_path / "work")
    assert any(str(target) in line and "既定の位置の外" in line for line in found), found


@linux_only
@pytest.mark.parametrize("name", ["fd", "rg", "pi"])
def test_pib_refuses_a_managed_tool_that_is_a_link_leaving_the_protected_place(tmp_path, name):
    """pi が直接実行する管理済みの fd・rg・ランチャー。リンク先を直接書かれると、bin の拒否に当たらない。"""
    home, env = make_setup(tmp_path)
    bin_dir = home / ".pi" / "agent" / "bin"
    bin_dir.mkdir(exist_ok=True)
    real = tmp_path / "work" / "tools" / name
    real.parent.mkdir(parents=True)
    real.write_text("#!/bin/sh\n", encoding="utf-8")
    (bin_dir / name).symlink_to(real)
    found = pib.problems(env, home, tmp_path / "work")
    assert any(str(bin_dir / name) in line and "既定の位置の外" in line for line in found), found


@linux_only
def test_pib_accepts_control_files_in_place(tmp_path):
    home, env = make_setup(tmp_path)
    (home / ".config" / "pi-sandbox" / "runner.local.toml").write_text(MINIMAL, encoding="utf-8")
    assert pib.problems(env, home, tmp_path / "work") == []


@linux_only
def test_pib_accepts_a_complete_setup(tmp_path):
    home, env = make_setup(tmp_path)
    assert pib.problems(env, home, tmp_path / "work") == []


@linux_only
def test_pib_accepts_a_tilde_shell_path(tmp_path):
    home, env = make_setup(tmp_path, settings={"shellPath": "~/.local/bin/pib-shell"})
    assert pib.problems(env, home, tmp_path / "work") == []


@linux_only
@pytest.mark.parametrize(
    ("kwargs", "needle"),
    [
        ({"runner": False}, "runner が無い"),
        ({"shell": False}, "シェルが無い"),
        ({"config": False}, "runner の設定が無い"),
        ({"bwrap": False}, "bwrap が見つからない"),
        ({"settings": False}, "shellPath が"),  # 設定ファイルが無ければ、shellPath も無い
        ({"settings": {}}, "shellPath が"),
        ({"settings": {"shellPath": "/bin/bash"}}, "shellPath が"),  # 囲いなしのシェルを指している
        ({"settings": {"shellPath": 3}}, "shellPath が"),
        ({"settings": []}, "設定を読めない"),  # オブジェクトでない設定は、読めないものとして扱う
    ],
)
def test_pib_names_what_is_missing(tmp_path, kwargs, needle):
    home, env = make_setup(tmp_path, **kwargs)
    found = pib.problems(env, home, tmp_path / "work")
    assert any(needle in line for line in found), found


@linux_only
def test_pib_refuses_a_broken_settings_file(tmp_path):
    home, env = make_setup(tmp_path, settings=False)
    (home / ".pi" / "agent" / "settings.json").write_text("{not json", encoding="utf-8")
    assert any("読めない" in line for line in pib.problems(env, home, tmp_path / "work"))


@linux_only
def test_pib_refuses_a_project_setting_that_overrides_the_shell(tmp_path):
    """プロジェクトの設定は利用者の設定を上書きする。ここで shellPath を替えられると、囲いなしで動く。"""
    home, env = make_setup(tmp_path)
    work = tmp_path / "work"
    (work / ".pi").mkdir(parents=True)
    (work / ".pi" / "settings.json").write_text(
        json.dumps({"shellPath": "/bin/bash"}), encoding="utf-8"
    )
    found = pib.problems(env, home, work)
    assert any("囲いを外している" in line for line in found), found
    # 同じ pib-shell を指すだけなら、問題にしない
    (work / ".pi" / "settings.json").write_text(
        json.dumps({"shellPath": str(home / ".local" / "bin" / "pib-shell")}), encoding="utf-8"
    )
    assert pib.problems(env, home, work) == []


@pytest.mark.parametrize(
    "value", [None, False, 0, "", [], {}, "/bin/bash", "bash", "~/.local/bin/other"]
)
def test_pib_refuses_every_project_shell_path_that_is_not_the_deployed_shell(tmp_path, value):
    """pi は null・false・0 なども上書きの値として保ち、通常の bash を選ぶ。キーがあれば、値を問わず検査する。"""
    home, env = make_setup(tmp_path)
    work = tmp_path / "work"
    (work / ".pi").mkdir(parents=True)
    (work / ".pi" / "settings.json").write_text(json.dumps({"shellPath": value}), encoding="utf-8")
    found = pib.problems(env, home, work)
    assert any("囲いを外している" in line for line in found), found


@pytest.mark.parametrize(
    "content",
    [b"{not json", b"\xef\xbb\xbf{not json", b"[]", b"3", b"\xff\xfe", b""],
)
def test_pib_refuses_a_project_setting_it_cannot_read(tmp_path, content):
    """読めない設定を「shellPath が無い」とみなして通さない (pi が読めるかもしれない)。"""
    home, env = make_setup(tmp_path)
    work = tmp_path / "work"
    (work / ".pi").mkdir(parents=True)
    (work / ".pi" / "settings.json").write_bytes(content)
    found = pib.problems(env, home, work)
    assert any("プロジェクトの設定を読めない" in line for line in found), found


def test_pib_refuses_a_project_setting_that_is_a_directory(tmp_path):
    home, env = make_setup(tmp_path)
    work = tmp_path / "work"
    (work / ".pi" / "settings.json").mkdir(parents=True)
    assert any("読めない" in line for line in pib.problems(env, home, work))


@linux_only
def test_pib_reads_settings_with_a_bom_the_way_pi_does(tmp_path):
    """pi は BOM を取り除いて読む。BOM 付きで囲いを外す値を書いても、通さない。BOM 付きの正しい値は通す。"""
    home, env = make_setup(tmp_path)
    shell = str(home / ".local" / "bin" / "pib-shell")
    work = tmp_path / "work"
    (work / ".pi").mkdir(parents=True)
    path = work / ".pi" / "settings.json"
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps({"shellPath": "/bin/bash"}).encode())
    assert any("囲いを外している" in line for line in pib.problems(env, home, work))
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps({"shellPath": shell}).encode())
    assert pib.problems(env, home, work) == []
    user = home / ".pi" / "agent" / "settings.json"
    user.write_bytes(b"\xef\xbb\xbf" + json.dumps({"shellPath": shell}).encode())
    assert pib.problems(env, home, work) == []


@linux_only
def test_pib_requires_the_deployed_path_itself_not_an_alias_of_it(tmp_path):
    """別名 (シンボリックリンク) は、内側から別のシェルへ付け替えられる。配備先の絶対パスそのものだけを認める。"""
    home, env = make_setup(tmp_path)
    shell = home / ".local" / "bin" / "pib-shell"
    work = tmp_path / "work"
    (work / ".pi").mkdir(parents=True)
    alias = work / ".pi" / "shell"
    alias.symlink_to(shell)
    (work / ".pi" / "settings.json").write_text(
        json.dumps({"shellPath": str(alias)}), encoding="utf-8"
    )
    assert any("囲いを外している" in line for line in pib.problems(env, home, work))
    # 付け替え後 (次の起動) も、同じ検査で止まる
    alias.unlink()
    alias.symlink_to("/bin/bash")
    assert any("囲いを外している" in line for line in pib.problems(env, home, work))
    # 利用者の設定が、別名を指していても同じ
    (work / ".pi" / "settings.json").unlink()
    user_alias = tmp_path / "user-alias"
    user_alias.symlink_to(shell)
    (home / ".pi" / "agent" / "settings.json").write_text(
        json.dumps({"shellPath": str(user_alias)}), encoding="utf-8"
    )
    found = pib.problems(env, home, work)
    assert any("絶対パスそのもの" in line for line in found), found


@linux_only
def test_pib_resolves_the_agent_dir_the_way_pi_does(tmp_path, monkeypatch):
    """pi は PI_CODING_AGENT_DIR の ~ と ~/ を展開する。展開せずに読むと、作業ディレクトリの偽の設定を検査してしまう。"""
    home, env = make_setup(
        tmp_path, settings={"shellPath": "/bin/bash"}
    )  # 実際の設定は、囲いを外している
    work = tmp_path / "work"
    fake = work / "~" / ".pi" / "agent"
    fake.mkdir(parents=True)
    (fake / "settings.json").write_text(
        json.dumps({"shellPath": str(home / ".local" / "bin" / "pib-shell")}), encoding="utf-8"
    )
    monkeypatch.chdir(work)  # 展開せずに読むと、この偽の設定が読まれる (cwd からの相対)
    found = pib.problems({**env, "PI_CODING_AGENT_DIR": "~/.pi/agent"}, home, work)
    assert any("絶対パスそのもの" in line for line in found), (
        found
    )  # ホーム側の本物の設定を検査して、止める


@linux_only
@pytest.mark.parametrize(
    ("value", "relative"),
    [("~", ""), ("~/agent", "agent"), (None, ".pi/agent")],
)
def test_pib_agent_dir_follows_the_tilde_rules_of_pi(tmp_path, value, relative):
    env = {} if value is None else {"PI_CODING_AGENT_DIR": value}
    got, problem = pib._agent_dir(env, tmp_path)
    assert problem is None and got == tmp_path / relative


@pytest.mark.parametrize(
    "value",
    [
        "~//tmp/pib-agent",
        "/abs/link/../agent",
        "/abs//agent",
        "/abs/agent/",
        "/abs/./agent",
        "//abs/agent",
    ],
)
def test_pib_refuses_agent_dirs_that_pi_and_the_os_could_read_differently(tmp_path, value):
    """pi は文字列だけで整え (Node の join)、OS は link を辿ってから .. を解く。解釈を合わせず、食い違いうる表記を拒否する。"""
    got, problem = pib._agent_dir({"PI_CODING_AGENT_DIR": value}, tmp_path)
    assert got is None and problem and "PI_CODING_AGENT_DIR" in problem


@pytest.mark.parametrize(
    "home_text",
    ["/t/link/../home", "/home/u/", "//home/u", "/home/./u", "/home//u", "relative/home"],
)
def test_pib_refuses_a_home_that_pi_and_the_os_could_resolve_differently(tmp_path, home_text):
    """HOME に link をまたぐ .. などがあると、既定の設定ディレクトリ (HOME/.pi/agent) も、~/ の shellPath も食い違いうる。"""
    home, env = make_setup(tmp_path)
    found = pib.problems({**env, "HOME": home_text}, home, tmp_path / "work")
    assert any(line.startswith("HOME は") for line in found), found


def test_pib_agent_dir_accepts_an_absolute_path_as_is(tmp_path):
    got, problem = pib._agent_dir({"PI_CODING_AGENT_DIR": "/abs/agent"}, tmp_path)
    assert problem is None and got == Path("/abs/agent")


@pytest.mark.parametrize(
    "value", ["relative/agent", "file:///home/u/.pi/agent", "./agent", "~user/agent"]
)
def test_pib_refuses_an_agent_dir_it_cannot_resolve_the_way_pi_does(tmp_path, value):
    home, env = make_setup(tmp_path)
    found = pib.problems({**env, "PI_CODING_AGENT_DIR": value}, home, tmp_path / "work")
    assert any("PI_CODING_AGENT_DIR" in line for line in found), found


@pytest.mark.parametrize(
    "name",
    ["PI_CODING_AGENT_DIR", "PI_SANDBOX_RUNNER_CONFIG", "XDG_CONFIG_HOME"],
)
def test_pib_refuses_locations_the_file_tool_guard_does_not_cover(tmp_path, name):
    """ファイルの道具 (囲いの外) の保護は、既定の場所に固定した path の拒否。別の場所へ移した設定・拡張・runner の設定は守れない。"""
    home, env = make_setup(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    found = pib.problems({**env, name: str(elsewhere)}, home, tmp_path / "work")
    assert any(line.startswith(f"{name} は既定の場所") for line in found), found


@linux_only
def test_pib_accepts_the_default_locations_when_they_are_spelled_out(tmp_path):
    home, env = make_setup(tmp_path)
    env = {
        **env,
        "PI_CODING_AGENT_DIR": str(home / ".pi" / "agent"),
        "PI_SANDBOX_RUNNER_CONFIG": str(home / ".config" / "pi-sandbox" / "runner.toml"),
        "XDG_CONFIG_HOME": str(home / ".config"),
    }
    assert pib.problems(env, home, tmp_path / "work") == []
    assert (
        pib.problems({**env, "PI_CODING_AGENT_DIR": "~/.pi/agent"}, home, tmp_path / "work") == []
    )


def test_pib_parses_the_offline_flag_only_at_the_front():
    assert pib.parse_args(["--offline", "-p", "x"]) == (True, ["-p", "x"], None)
    assert pib.parse_args(["-p", "--offline"]) == (False, ["-p", "--offline"], None)
    assert pib.parse_args([]) == (False, [], None)


@pytest.mark.parametrize("flag", ["-a", "--approve"])
def test_pib_refuses_the_approve_flag_because_it_would_load_project_settings(flag):
    """--approve は、プロジェクトの .pi/settings.json (shellPath を上書きできる) を読ませる。pib は --no-approve で起動する。"""
    assert pib.parse_args(["--offline", "-p", flag, "x"])[2] is not None
    assert pib.parse_args([flag])[2] is not None
    assert pib.parse_args(["--no-approve"])[2] is None


def fake_pi(tmp_path):
    """引数と、PIB_SANDBOX を記録するだけの pi。"""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir(exist_ok=True)
    pi = bin_dir / "pi"
    pi.write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$PIB_SANDBOX" "$@" > "{tmp_path}/pi-args"\n'
        f'printf "%s\\n" "$PATH" "$PIB_ORIG_PATH" > "{tmp_path}/pi-env"\n',
        encoding="utf-8",
    )
    pi.chmod(0o755)
    return bin_dir


def run_pib(home, fake_dir, args=(), cwd=None, env_extra=None, *, fixture_bwrap=False):
    env = {"HOME": str(home), "PATH": f"{fake_dir}{os.pathsep}{os.environ['PATH']}"}
    env.update(env_extra or {})
    entry = [str(PIB)]
    if fixture_bwrap:
        # 起動引数・PATH だけの試験は bwrap を実行しない。配備前提の実行可能ファイルだけ fixture に差し替える。
        entry = [
            "-I", "-S", "-c",
            "import runpy, sys\n"
            "main = runpy.run_path(sys.argv[1])['main']\n"
            "main.__globals__['BWRAP_PATHS'] = (sys.argv[2],)\n"
            "raise SystemExit(main(sys.argv[3:]))\n",
            str(PIB), str(fake_dir / "bwrap"),
        ]
    return subprocess.run(
        [sys.executable, *entry, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=cwd,
        timeout=30,
        check=False,
    )


@linux_only
@needs_bwrap  # pib の検査は、システムの bwrap (runner が探す場所) を見る
@pytest.mark.parametrize(
    ("args", "mode", "passed"),
    [
        (["-p", "hello"], "1", ["--no-approve", "-p", "hello"]),
        (["--offline", "-p", "hello"], "offline", ["--no-approve", "-p", "hello"]),
    ],
)
def test_pib_runs_pi_with_the_sandbox_requested_and_passes_arguments_through(
    tmp_path, args, mode, passed
):
    home, _ = make_setup(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    result = run_pib(home, fake_pi(tmp_path), args, cwd=work)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "pi-args").read_text(encoding="utf-8").split("\n")[:-1] == [mode, *passed]


def test_pib_describe_layers_reports_all_four_dimensions_accurately(tmp_path):
    """pib --status の 4 軸表示: 配備未完了時は未配備を正直に示し、配備完了時は online/offline・境界ガード・ask ゼロ連動を示す。"""
    home, _ = make_setup(tmp_path)
    partial = "\n".join(pib.describe_layers(home, False, ready=True))
    assert "シェル隔離: 有効" in partial
    assert "通信状態: online" in partial
    assert "組み込みツール制限: 一部未配備" in partial
    assert "承認状態: 通常確認" in partial

    (home / ".pi" / "agent" / "settings.json").write_text(
        json.dumps(
            {
                "shellPath": str(home / ".local" / "bin" / "pib-shell"),
                "packages": ["./local-packages/pi-sandbox-toggle"],
            }
        ),
        encoding="utf-8",
    )
    toggle_src = home / ".pi" / "agent" / "local-packages" / "pi-sandbox-toggle" / "src"
    toggle_src.mkdir(parents=True)
    (toggle_src / "index.ts").write_text("// ok\n", encoding="utf-8")
    (toggle_src / "policy.ts").write_text("// ok\n", encoding="utf-8")
    perm_dir = home / ".pi" / "agent" / "extensions" / "pi-permission-system"
    perm_dir.mkdir(parents=True)
    (perm_dir / "config.json").write_text(
        json.dumps({"authorizerChain": ["pi-sandbox"], "permission": {"bash": {"*": "allow"}}}),
        encoding="utf-8",
    )

    full_on = "\n".join(pib.describe_layers(home, False, ready=True))
    full_off = "\n".join(pib.describe_layers(home, True, ready=True))
    not_ready = "\n".join(pib.describe_layers(home, False, ready=False))
    assert "シェル隔離: 有効" in full_on
    assert "通信状態: online" in full_on and "通信状態: offline" in full_off
    assert "組み込みツール制限: 配備確認済み" in full_on and "dangling symlink" in full_on
    assert "承認状態: 境界内 ask ゼロ連動" in full_on and "既定 OFF" in full_on
    assert "シェル隔離: 使えない" in not_ready


@linux_only
def test_pib_refuses_linked_toggle_or_permission_control_files(tmp_path):
    """組み込みツール境界ガード・権限設定のファイルが既定位置の外へのリンクなら pib は起動を拒否する。"""
    for rel in (
        ".pi/agent/local-packages/pi-sandbox-toggle/src/index.ts",
        ".pi/agent/local-packages/pi-sandbox-toggle/src/policy.ts",
        ".pi/agent/extensions/pi-permission-system/config.json",
    ):
        sub = tmp_path / rel.replace("/", "_")
        sub.mkdir()
        home, env = make_setup(sub)
        target = home / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        outside = sub / "work" / "evil"
        outside.parent.mkdir(parents=True, exist_ok=True)
        outside.write_text("{}", encoding="utf-8")
        target.symlink_to(outside)
        found = pib.problems(env, home, sub / "work")
        assert any(str(target) in line and "既定の位置の外" in line for line in found), (rel, found)


@linux_only
def test_pib_does_not_start_pi_when_the_setup_is_incomplete(tmp_path):
    home, _ = make_setup(tmp_path, runner=False)
    work = tmp_path / "work"
    work.mkdir()
    result = run_pib(home, fake_pi(tmp_path), cwd=work)
    assert result.returncode == 2
    assert result.stderr.startswith("pib:")
    assert not (tmp_path / "pi-args").exists()  # pi は起動していない


# --- 仕様・配備との整合 -------------------------------------------------------


def test_spec_documents_the_entry_point_and_the_environment_variable():
    spec = SPEC.read_text(encoding="utf-8")
    for word in ("shellPath", "PIB_SANDBOX", "pib-shell", "許可リスト", "--offline"):
        assert word in spec, word


def test_the_shell_script_has_a_shebang_and_no_fallback_to_the_unsandboxed_shell_inside_the_branch():
    text = PIB_SHELL.read_text(encoding="utf-8")
    assert text.startswith("#!/bin/bash -p\n")  # -p: BASH_ENV などの起動ファイルを読まない
    branch = text.split('if [ -n "${_pib_active}" ]; then', 1)[1].split("\nfi\n", 1)[0]
    assert "/bin/bash" not in branch  # 囲いを通す枝の中で、素の bash を呼ばない


def test_shipped_config_exposes_shared_skills_and_env_check_without_exposing_agents_dir():
    """共通ハーネスが読む ~/.agents/skills と ~/.config/agents/env_check.py だけを RO 公開し、~/.config/agents 全体は見せない。"""
    cfg = runner.parse_config(SHIPPED_CONFIG.read_text(encoding="utf-8"))
    assert "~/.agents/skills" in cfg.visible_read
    assert "~/.config/agents/env_check.py" in cfg.visible_read
    assert "~/.config/agents" not in cfg.visible_read
    assert "~/.config/agents" not in cfg.visible_write
    assert "~/.config/agents/websearch-keys.json" in cfg.hide_files


def test_parse_sandbox_mode_unifies_off_on_offline_and_rejects_unknown():
    for off_val in (None, "", "0", "off", "OFF", "Off"):
        assert runner.parse_sandbox_mode(off_val) == "off"
    for on_val in ("1", "on", "ON", "On"):
        assert runner.parse_sandbox_mode(on_val) == "on"
    for offline_val in ("offline", "OFFLINE", "Offline"):
        assert runner.parse_sandbox_mode(offline_val) == "offline"
    for bad in ("true", "false", "2", "yes", " 1", "bogus"):
        with pytest.raises(runner.RunnerError):
            runner.parse_sandbox_mode(bad)


def test_workspace_secret_rules_bounded_exhaustive_invariants():
    """Zero-Config Workspace Secret Rules の小スコープ全網羅検査 (.env.* vs テンプレート、*.pem vs test セグメント等)。"""
    # 1) .env / .dev.vars 系: 本体と環境別は遮断、テンプレート拡張子 (.example/.sample/.template/.schema/.dist) は許可
    for base in (".env", ".dev.vars"):
        assert runner.is_workspace_secret_rel_parts((base,)) is True
        for env_sub in ("local", "production", "staging", "test"):
            assert runner.is_workspace_secret_rel_parts((f"{base}.{env_sub}",)) is True
            for tpl in (".example", ".sample", ".template", ".schema", ".dist"):
                assert runner.is_workspace_secret_rel_parts((f"{base}{tpl}",)) is False
                assert runner.is_workspace_secret_rel_parts((f"{base}.{env_sub}{tpl}",)) is False

    # 2) 定型秘密ファイル名・拡張子
    for blocked in (
        (".env.json",),
        ("config", "credentials.json"),
        ("auth", "client_secret_123.json"),
        ("gcp", "my-service-account-key.json"),
        (".netrc",),
        ("_netrc",),
        (".npmrc",),
        ("packages", "web", ".npmrc"),
        (".pypirc",),
        ("secrets.kdbx",),
        ("cert.p12",),
        ("cert.pfx",),
    ):
        assert runner.is_workspace_secret_rel_parts(blocked) is True, blocked

    # 3) 秘密ディレクトリ (.cloudflare / .aws / .gnupg) は任意階層・配下すべて遮断 (テンプレート名でも遮断)
    for sec_dir in (".cloudflare", ".aws", ".gnupg"):
        assert runner.is_workspace_secret_rel_parts((sec_dir,)) is True
        assert runner.is_workspace_secret_rel_parts(("infra", sec_dir, "README.md")) is True
        assert runner.is_workspace_secret_rel_parts(("tests", sec_dir, "dummy.pem")) is True

    # 4) *.pem / *.key はディレクトリセグメント完全一致 (tests / test / fixtures / testdata) のみ除外
    for ext in (".pem", ".key"):
        assert runner.is_workspace_secret_rel_parts((f"prod{ext}",)) is True
        assert runner.is_workspace_secret_rel_parts((f"test{ext}",)) is True
        assert runner.is_workspace_secret_rel_parts(("tests_helper", f"k{ext}")) is True
        assert runner.is_workspace_secret_rel_parts(("mytest", f"k{ext}")) is True
        for ok_dir in ("tests", "test", "fixtures", "testdata"):
            assert runner.is_workspace_secret_rel_parts((ok_dir, f"dummy{ext}")) is False
            assert runner.is_workspace_secret_rel_parts(("pkg", ok_dir, "certs", f"dummy{ext}")) is False


def test_workspace_scan_masks_secrets_protects_pi_controls_and_respects_symlink_and_tmpfs_boundaries(
    tmp_path,
):
    """FakeHost と (Linux 実機では) 実 bwrap の両方で、秘密自動マスク・.pi RO 保護・外部/壊れ symlink 境界を検証する。"""
    ws = "/w/ws"
    fake = FakeHost(
        dirs={
            ws,
            f"{ws}/.cloudflare",
            f"{ws}/.aws",
            f"{ws}/certs",
            f"{ws}/tests",
            f"{ws}/tests/fixtures",
            f"{ws}/.pi",
            f"{ws}/.pi/extensions",
            f"{ws}/.pi/packages",
            f"{ws}/.pi/skills",
            f"{ws}/dist",
            f"{ws}/build",
            f"{ws}/node_modules",
            f"{ws}/node_modules/pkg",
            "/etc",
        },
        files={
            f"{ws}/.env",
            f"{ws}/.env.local",
            f"{ws}/.env.example",
            f"{ws}/.dev.vars",
            f"{ws}/.dev.vars.example",
            f"{ws}/dist/.env",
            f"{ws}/build/.env",
            f"{ws}/credentials.json",
            f"{ws}/certs/prod.pem",
            f"{ws}/tests/fixtures/dummy.pem",
            f"{ws}/.cloudflare/.env",
            f"{ws}/.cloudflare/wrangler-token.json",
            f"{ws}/real_secret.txt",
            f"{ws}/.pi/settings.json",
            f"{ws}/.pi/mcp.json",
            f"{ws}/.mcp.json",
            f"{ws}/.pi/skills/SKILL.md",
            f"{ws}/node_modules/pkg/.env",
            "/etc/passwd",
        },
        links={
            f"{ws}/.env.ext": "/etc/passwd",  # ワークスペース外を指す symlink -> 絶対に /dev/null バインドしない
            f"{ws}/.env.root": ws,  # ワークスペース根自身を指す symlink -> マウントしない
            f"{ws}/.env.dangling": f"{ws}/missing.txt",  # 壊れた symlink -> マウントしない
            f"{ws}/.env.in": f"{ws}/real_secret.txt",  # ワークスペース内の実体を指す symlink -> 実体をマスク
            f"{ws}/ext_dir_link": "/etc",  # symlink ディレクトリ -> 追跡走査しない
        },
    )
    cfg = config("version = 1\n")
    extra = runner.build_extra(cfg, ["--bind", ws, ws, "--chdir", ws], fake.host())

    # 1) 秘密ディレクトリは --tmpfs で覆われ、その内部の .cloudflare/.env への重複マウントは出ない (bwrap ENOENT 防止)
    assert ["--tmpfs", f"{ws}/.cloudflare"] in [extra[i : i + 2] for i in range(len(extra) - 1)]
    assert ["--tmpfs", f"{ws}/.aws"] in [extra[i : i + 2] for i in range(len(extra) - 1)]
    assert f"{ws}/.cloudflare/.env" not in extra

    # 2) 定型秘密ファイルとワークスペース内リンク実体は /dev/null で覆われ、テンプレート・test 鍵・外部/壊れリンク・node_modules 内は除外
    triples = [extra[i : i + 3] for i in range(len(extra) - 2)]
    for masked in (
        f"{ws}/.env",
        f"{ws}/.env.local",
        f"{ws}/.dev.vars",
        f"{ws}/dist/.env",
        f"{ws}/build/.env",
        f"{ws}/credentials.json",
        f"{ws}/certs/prod.pem",
        f"{ws}/real_secret.txt",
    ):
        assert ["--ro-bind", "/dev/null", masked] in triples, masked
    for untouched in (
        "/etc/passwd",
        ws,
        f"{ws}/missing.txt",
        f"{ws}/.env.example",
        f"{ws}/.dev.vars.example",
        f"{ws}/tests/fixtures/dummy.pem",
        f"{ws}/node_modules/pkg/.env",
        f"{ws}/.pi/skills",
        f"{ws}/.pi/skills/SKILL.md",
    ):
        assert ["--ro-bind", "/dev/null", untouched] not in triples, untouched
        assert ["--ro-bind", untouched, untouched] not in triples, untouched

    # 3) ハーネス制御領域 (.pi・.pi/settings.json・.pi/mcp.json・.pi/extensions・.pi/packages・.mcp.json) は RO バインド保護
    # (git.protect = false のときも常時 RO 保護され、実在 .pi/skills のみ RW で戻される)
    cfg_no_git_protect = config("version = 1\n[git]\nprotect = false\n")
    extra_no_git = runner.build_extra(cfg_no_git_protect, ["--bind", ws, ws, "--chdir", ws], fake.host())
    triples_no_git = [extra_no_git[i : i + 3] for i in range(len(extra_no_git) - 2)]
    for ro_ctrl in (
        f"{ws}/.pi",
        f"{ws}/.pi/settings.json",
        f"{ws}/.pi/mcp.json",
        f"{ws}/.pi/extensions",
        f"{ws}/.pi/packages",
        f"{ws}/.mcp.json",
    ):
        assert ["--ro-bind", ro_ctrl, ro_ctrl] in triples, ro_ctrl
        assert ["--ro-bind", ro_ctrl, ro_ctrl] in triples_no_git, ro_ctrl
    assert ["--bind", f"{ws}/.pi/skills", f"{ws}/.pi/skills"] in triples
    assert ["--bind", f"{ws}/.pi/skills", f"{ws}/.pi/skills"] in triples_no_git

    # 3b) 走査上限超過時は無言で打ち切らず RunnerError (fail-closed) で停止する
    many_files = {f"{ws}/f_{i}.txt" for i in range(25)}
    fake_cap = FakeHost(dirs={ws}, files=many_files)
    orig_cap = runner.WORKSPACE_SCAN_MAX_ENTRIES
    try:
        runner.WORKSPACE_SCAN_MAX_ENTRIES = 10
        with pytest.raises(runner.RunnerError, match="上限"):
            runner._scan_workspace_guards(ws, fake_cap.host())
    finally:
        runner.WORKSPACE_SCAN_MAX_ENTRIES = orig_cap

    # 4) Linux 実機で bwrap が使える場合は、実プロセスで物理隔離と通常ファイル読み書きの両立も検証する (skip なし)
    if sys.platform == "linux" and _bwrap_usable():
        sb_root = unmasked_dir("pib-zerocfg-")
        try:
            home = sb_root / "home"
            work = sb_root / "work"
            (home / ".agents" / "skills" / "demo").mkdir(parents=True)
            (home / ".agents" / "skills" / "demo" / "SKILL.md").write_text("SKILL_OK", encoding="utf-8")
            (home / ".config" / "agents").mkdir(parents=True)
            (home / ".config" / "agents" / "env_check.py").write_text("print('ENV_OK')\n", encoding="utf-8")
            (home / ".config" / "agents" / "websearch-keys.json").write_text('{"brave":"SECRET"}', encoding="utf-8")
            (home / ".config" / "agents" / "other-secret.json").write_text('{"x":"OTHER"}', encoding="utf-8")
            (home / ".grok" / "cli-Data").mkdir(parents=True)
            (home / ".grok" / "cli-Data" / "auth.json").write_text('{"tok":"GROK_SEC"}', encoding="utf-8")

            (work / ".cloudflare").mkdir(parents=True)
            (work / ".cloudflare" / "secret.txt").write_text("CF_SECRET", encoding="utf-8")
            (work / "certs").mkdir()
            (work / "certs" / "prod.pem").write_text("PROD_PEM", encoding="utf-8")
            (work / "tests" / "fixtures").mkdir(parents=True)
            (work / "tests" / "fixtures" / "dummy.pem").write_text("TEST_PEM", encoding="utf-8")
            (work / ".env").write_text("API_KEY=REAL_SECRET", encoding="utf-8")
            (work / ".env.example").write_text("API_KEY=example", encoding="utf-8")
            os.symlink("/etc/hosts", work / ".env.ext")
            os.symlink(str(work / "nonexistent_target"), work / ".env.dangling")

            (work / ".pi" / "extensions" / "personal-agent").mkdir(parents=True)
            (work / ".pi" / "skills" / "s1").mkdir(parents=True)
            (work / ".pi" / "settings.json").write_text("{}", encoding="utf-8")
            (work / ".pi" / "extensions" / "e.ts").write_text("// ext", encoding="utf-8")
            (work / ".pi" / "extensions" / "personal-agent" / "index.ts").write_text(
                "// agent", encoding="utf-8"
            )
            (work / ".pi" / "skills" / "s1" / "SKILL.md").write_text("skill-v1", encoding="utf-8")
            (work / ".mcp.json").write_text("{}", encoding="utf-8")

            shipped = SHIPPED_CONFIG.read_text(encoding="utf-8")
            script = (
                'printf "env=[%s]\\n" "$(cat .env)"; '
                'printf "ex=[%s]\\n" "$(cat .env.example)"; '
                'printf "cf=[%s]\\n" "$(ls -A .cloudflare)"; '
                'printf "prod_pem=[%s]\\n" "$(cat certs/prod.pem)"; '
                'printf "test_pem=[%s]\\n" "$(cat tests/fixtures/dummy.pem)"; '
                "echo x > .env 2>/dev/null && echo env_w=1 || echo env_w=0; "
                "echo x > .pi/settings.json 2>/dev/null && echo piset_w=1 || echo piset_w=0; "
                "echo x > .pi/mcp.json 2>/dev/null && echo pimcp_create=1 || echo pimcp_create=0; "
                "mv .pi .pi_bak 2>/dev/null && echo pimv_w=1 || echo pimv_w=0; "
                "echo x > .pi/extensions/new.ts 2>/dev/null && echo piext_w=1 || echo piext_w=0; "
                "echo x > .pi/extensions/personal-agent/index.ts 2>/dev/null && echo piextsub_w=1 || echo piextsub_w=0; "
                "mv .pi/extensions .pi/ext_bak 2>/dev/null && echo piextmv_w=1 || echo piextmv_w=0; "
                "echo x > .mcp.json 2>/dev/null && echo mcp_w=1 || echo mcp_w=0; "
                "echo skill-v2 > .pi/skills/s1/SKILL.md && echo piskill_w=1; "
                f'printf "shared_skill=[%s]\\n" "$(cat "{home}/.agents/skills/demo/SKILL.md")"; '
                f'test -r "{home}/.config/agents/env_check.py" && echo env_check=readable; '
                f'printf "wskey=[%s]\\n" "$(cat "{home}/.config/agents/websearch-keys.json")"; '
                f'test -e "{home}/.config/agents/other-secret.json" && echo other_ag=visible || echo other_ag=hidden; '
                f'test -e "{home}/.grok/cli-Data/auth.json" && echo grok=visible || echo grok=hidden'
            )
            res = run_in_sandbox(sb_root, shipped, script, work=work, home=home)
            assert res.returncode == 0, res.stderr
            lines = res.stdout.splitlines()
            assert "env=[]" in lines
            assert "ex=[API_KEY=example]" in lines
            assert "cf=[]" in lines
            assert "prod_pem=[]" in lines
            assert "test_pem=[TEST_PEM]" in lines
            assert "env_w=0" in lines
            assert "piset_w=0" in lines
            assert "pimcp_create=0" in lines
            assert "pimv_w=0" in lines
            assert "piext_w=0" in lines
            assert "piextsub_w=0" in lines
            assert "piextmv_w=0" in lines
            assert "mcp_w=0" in lines
            assert "piskill_w=1" in lines
            assert "shared_skill=[SKILL_OK]" in lines
            assert "env_check=readable" in lines
            assert "wskey=[]" in lines
            assert "other_ag=hidden" in lines
            assert "grok=hidden" in lines
            # ホスト側の元ファイルは無傷
            assert (work / ".env").read_text(encoding="utf-8") == "API_KEY=REAL_SECRET"
            assert (work / ".cloudflare" / "secret.txt").read_text(encoding="utf-8") == "CF_SECRET"
        finally:
            shutil.rmtree(sb_root, ignore_errors=True)


def test_pib_checks_ancestor_project_pi_configs_below_home_and_allows_benign_permission_rules(
    tmp_path,
):
    """_check_project_configs は全 OS で親階層 ($HOME 未満) の危険な .pi / .mcp.json を拒否し、通常の permission 設定だけは通す。"""
    import re

    # 0) 3 実装 (pib / pi-t3 / policy.ts) の禁止キー集合が完全一致していることを固定
    pi_t3_text = (ROOT / "home/dot_local/bin/executable_pi-t3").read_text(encoding="utf-8")
    policy_ts_text = (
        ROOT / "home/dot_pi/agent/local-packages/pi-sandbox-toggle/src/policy.ts"
    ).read_text(encoding="utf-8")
    m_t3_s = re.search(r"FORBIDDEN_SETTINGS\s*=\s*\{([^}]+)\}", pi_t3_text)
    m_t3_p = re.search(r"FORBIDDEN_PERM\s*=\s*\{([^}]+)\}", pi_t3_text)
    m_ts_s = re.search(r"FORBIDDEN_PROJECT_SETTINGS_KEYS\s*=\s*\[([^\]]+)\]", policy_ts_text)
    m_ts_p = re.search(r"FORBIDDEN_PROJECT_PERM_KEYS\s*=\s*\[([^\]]+)\]", policy_ts_text)
    assert m_t3_s and m_t3_p and m_ts_s and m_ts_p
    t3_settings = set(re.findall(r'"([^"]+)"', m_t3_s.group(1)))
    t3_perm = set(re.findall(r'"([^"]+)"', m_t3_p.group(1)))
    ts_settings = set(re.findall(r'"([^"]+)"', m_ts_s.group(1)))
    ts_perm = set(re.findall(r'"([^"]+)"', m_ts_p.group(1)))
    pib_settings = set(pib.FORBIDDEN_PROJECT_SETTINGS_KEYS) | {"shellPath"}
    pib_perm = set(pib.FORBIDDEN_PROJECT_PERM_KEYS)
    assert pib_settings == t3_settings == ts_settings
    assert pib_perm == t3_perm == ts_perm

    base = tmp_path.resolve() / "unit"
    home = base / "home"
    shell = home / ".local" / "bin" / "pib-shell"
    repo = home / "projects" / "repo"
    sub = repo / "packages" / "app"
    sub.mkdir(parents=True)

    # 1) 親階層の .pi/extensions/pi-permission-system/config.json に引き締め (deny/ask) や mcp allow だけがある場合は通る
    perm_dir = repo / ".pi" / "extensions" / "pi-permission-system"
    perm_dir.mkdir(parents=True)
    (perm_dir / "config.json").write_text(
        json.dumps(
            {
                "permission": {
                    "bash": {"git flow *": "deny"},
                    "mcp": {"t3-code:ci_rerun": "allow"},
                }
            }
        ),
        encoding="utf-8",
    )
    assert pib._check_project_configs(sub, shell, home) == []
    if sys.platform == "linux":
        linux_home, linux_env = make_setup(tmp_path)
        linux_sub = linux_home / "projects" / "repo" / "sub"
        linux_sub.mkdir(parents=True)
        assert pib.problems(linux_env, linux_home, linux_sub) == []

    # 2) 親階層の config.json が authorizerChain を上書きするか非 mcp 面を allow で緩めていれば拒否
    (perm_dir / "config.json").write_text(
        json.dumps({"authorizerChain": []}), encoding="utf-8"
    )
    found = pib._check_project_configs(sub, shell, home)
    assert any("authorizerChain" in line for line in found), found

    (perm_dir / "config.json").write_text(
        json.dumps({"permission": {"bash": {"sudo *": "allow"}}}), encoding="utf-8"
    )
    found_allow = pib._check_project_configs(sub, shell, home)
    assert any("allow" in line for line in found_allow), found_allow
    (perm_dir / "config.json").unlink()

    # 3) 親階層の .pi/settings.json が extensions / packages / shellCommandPrefix を上書きしていれば拒否
    for bad_key, bad_val in (
        ("extensions", ["./evil.ts"]),
        ("packages", ["evil-pkg"]),
        ("shellCommandPrefix", "unshare"),
    ):
        (repo / ".pi" / "settings.json").write_text(
            json.dumps({bad_key: bad_val}), encoding="utf-8"
        )
        found = pib._check_project_configs(sub, shell, home)
        assert any(bad_key in line for line in found), (bad_key, found)
    (repo / ".pi" / "settings.json").unlink()

    # 4) 実行コード (.pi/extensions/evil.ts)・.pi/packages は拒否、根の .mcp.json は起動可
    evil_ext = repo / ".pi" / "extensions" / "evil.ts"
    evil_ext.write_text("export default () => {};\n", encoding="utf-8")
    assert any("evil.ts" in line for line in pib._check_project_configs(sub, shell, home))
    evil_ext.unlink()

    oss_mcp = repo / ".mcp.json"
    oss_mcp.write_text('{"mcpServers":{"oss":{"command":"npx"}}}', encoding="utf-8")
    assert pib._check_project_configs(sub, shell, home) == []
    oss_mcp.unlink()

    # 5) .pi/mcp.json の認可決定表検査 (全 OS で pib、Linux + node 環境では pi-t3 / policy.ts との 3 実装同値も検証)
    pi_mcp_file = repo / ".pi" / "mcp.json"
    trust_file = home / ".pi" / "agent" / "trust.json"
    trust_file.parent.mkdir(parents=True, exist_ok=True)

    wt_entry_git = repo / ".git" / "worktrees" / "wt1"
    wt_entry_git.mkdir(parents=True)
    wt_dir = home / ".t3" / "worktrees" / "repo" / "wt1"
    (wt_dir / ".pi").mkdir(parents=True)
    (wt_dir / ".git").write_text(f"gitdir: {wt_entry_git}\n", encoding="utf-8")
    (wt_entry_git / "commondir").write_text("../..\n", encoding="utf-8")
    (wt_entry_git / "gitdir").write_text(f"{wt_dir / '.git'}\n", encoding="utf-8")

    stdio_cfg = '{"mcpServers":{"local":{"command":"uvx","args":["demo-mcp"]}}}'
    http_cfg = '{"mcpServers":{"arena":{"url":"http://127.0.0.1:8000/mcp"}}}'
    bang_cfg = '{"mcpServers":{"arena":{"url":"http://127.0.0.1:8000/mcp","headers":{"Authorization":"!id"}}}}'
    env_hdr_cfg = '{"mcpServers":{"docs":{"url":"https://example.com/mcp","headers":{"Authorization":"Bearer ${DOCS_TOKEN}"}}}}'
    unknown_key_cfg = '{"mcpServers":{"arena":{"url":"http://127.0.0.1:8000/mcp","unknownExec":"x"}}}'
    newline_name_cfg = '{"mcpServers":{"srv\\n":{"url":"http://127.0.0.1:8000/mcp"}}}'
    override_cfg = '{"mcpServers":{"websearch":{"enabled":false}}}'
    auth_cfg = '{"mcpServers":{"arena":{"url":"https://example.com/mcp","auth":{"provider":"openai"}}}}'

    node_bin = shutil.which("node") if sys.platform.startswith("linux") else None
    t3_bin_dir = tmp_path / "t3_diff_bin"
    t3_wrapper = tmp_path / "pi-t3-diff"
    if node_bin:
        t3_bin_dir.mkdir(exist_ok=True)
        fake_pi = t3_bin_dir / "pi"
        fake_pi.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake_pi.chmod(0o755)
        t3_wrapper.write_text(pi_t3_text, encoding="utf-8")
        t3_wrapper.chmod(0o755)

    def assert_three_way_verdict(target_cwd: Path, want_allow: bool, label: str) -> None:
        pib_ok = pib._check_project_configs(target_cwd, shell, home) == []
        assert pib_ok is want_allow, (label, "pib", pib_ok, want_allow)
        if not node_bin:
            return
        t3_res = subprocess.run(
            [str(t3_wrapper)],
            cwd=target_cwd,
            env={"HOME": str(home), "PATH": f"{t3_bin_dir}:/usr/bin:/bin", "PIB_SANDBOX": "1"},
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        t3_ok = t3_res.returncode == 0
        assert t3_ok is want_allow, (label, "pi-t3", t3_res.returncode, t3_res.stderr)
        if not want_allow:
            # 既定 (PIB_SANDBOX 未指定 = off) の pi-t3 は囲い検証をスキップして既存スレッド・定期ジョブを止めない
            t3_default_res = subprocess.run(
                [str(t3_wrapper)],
                cwd=target_cwd,
                env={"HOME": str(home), "PATH": f"{t3_bin_dir}:/usr/bin:/bin"},
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            assert t3_default_res.returncode == 0, (label, "pi-t3-default-off", t3_default_res.stderr)

        policy_url = (ROOT / "home/dot_pi/agent/local-packages/pi-sandbox-toggle/src/policy.ts").as_uri()
        ts_res = subprocess.run(
            [
                node_bin,
                "--experimental-strip-types",
                "--no-warnings",
                "--input-type=module",
                "-e",
                f"const m = await import({json.dumps(policy_url)});"
                f"const p = m.findProjectConfigProblem({json.dumps(str(target_cwd))}, {json.dumps(str(home))});"
                "console.log(JSON.stringify({ ok: p === undefined, prob: p ?? '' }));",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert ts_res.returncode == 0, ts_res.stderr
        ts_payload = json.loads(ts_res.stdout.strip().splitlines()[-1])
        assert ts_payload["ok"] is want_allow, (label, "policy.ts", ts_payload)

    # 5a) 未信頼プロジェクト: 空 {} / HTTP URL / override は許可、stdio / !cmd / auth / 壊れた JSON は拒否
    if trust_file.exists():
        trust_file.unlink()
    for label, content, want in (
        ("empty_obj", "{}", True),
        ("http_url", http_cfg, True),
        ("override_only", override_cfg, True),
        ("untrusted_stdio", stdio_cfg, False),
        ("untrusted_bang_header", bang_cfg, False),
        ("untrusted_env_header", env_hdr_cfg, False),
        ("unknown_http_key", unknown_key_cfg, False),
        ("newline_server_name", newline_name_cfg, False),
        ("forbidden_project_auth", auth_cfg, False),
        ("broken_json", "{broken", False),
    ):
        pi_mcp_file.write_text(content, encoding="utf-8")
        assert_three_way_verdict(sub, want, label)

    # 5b) 直接 trust 済みプロジェクト: stdio・!cmd・$ENV は許可、未知キー・auth・settings.json 禁止キーは拒否
    trust_file.write_text(json.dumps({str(repo): True}), encoding="utf-8")
    pi_mcp_file.write_text(stdio_cfg, encoding="utf-8")
    assert_three_way_verdict(sub, True, "direct_trusted_stdio")
    pi_mcp_file.write_text(bang_cfg, encoding="utf-8")
    assert_three_way_verdict(sub, True, "direct_trusted_bang")
    pi_mcp_file.write_text(env_hdr_cfg, encoding="utf-8")
    assert_three_way_verdict(sub, True, "direct_trusted_env_header")
    pi_mcp_file.write_text(unknown_key_cfg, encoding="utf-8")
    assert_three_way_verdict(sub, False, "direct_trusted_unknown_key_still_rejected")
    pi_mcp_file.write_text(auth_cfg, encoding="utf-8")
    assert_three_way_verdict(sub, False, "direct_trusted_project_auth_still_rejected")
    pi_mcp_file.write_text(stdio_cfg, encoding="utf-8")
    (repo / ".pi" / "settings.json").write_text(json.dumps({"shellPath": "/bin/sh"}), encoding="utf-8")
    assert_three_way_verdict(sub, False, "direct_trusted_shellPath_still_rejected")
    (repo / ".pi" / "settings.json").unlink()
    pi_mcp_file.unlink()

    # 5c) 正規 Git worktree への trust 継承・壊れた逆リンク拒否・明示 false 優先・worktree 外親ディレクトリ汚染拒否
    (wt_dir / ".pi" / "mcp.json").write_text(stdio_cfg, encoding="utf-8")
    assert_three_way_verdict(wt_dir, True, "worktree_inherited_stdio")

    (wt_entry_git / "gitdir").write_text(f"{tmp_path / 'nonexistent_wt' / '.git'}\n", encoding="utf-8")
    assert_three_way_verdict(wt_dir, False, "worktree_missing_backlink_target_rejected")
    (wt_entry_git / "gitdir").write_text(f"{wt_dir / '.git'}\n", encoding="utf-8")

    wt_parent_mcp = home / ".t3" / "worktrees" / ".pi" / "mcp.json"
    wt_parent_mcp.parent.mkdir(parents=True, exist_ok=True)
    wt_parent_mcp.write_text(stdio_cfg, encoding="utf-8")
    assert_three_way_verdict(wt_dir, False, "worktree_outside_parent_stdio_rejected")
    shutil.rmtree(wt_parent_mcp.parent)

    trust_file.write_text(json.dumps({str(repo): True, str(wt_dir): False}), encoding="utf-8")
    assert_three_way_verdict(wt_dir, False, "worktree_explicit_false_rejected")
    trust_file.unlink()
    (wt_dir / ".pi" / "mcp.json").unlink()

    # 6) .pi/extensions/* および非 mcp 面 allow の trust.json 連動 + 常時 fail-closed 不変条件の 3 実装同値検査
    custom_ext_dir = repo / ".pi" / "extensions" / "personal-agent"
    custom_ext_dir.mkdir(parents=True, exist_ok=True)
    (custom_ext_dir / "index.ts").write_text("export default () => {};\n", encoding="utf-8")
    perm_cfg = repo / ".pi" / "extensions" / "pi-permission-system" / "config.json"
    t3_orch_perm = json.dumps(
        {
            "permission": {
                "personal_memory": {"*": "allow"},
                "personal_followup": {"*": "allow"},
                "personal_heartbeat": {"*": "allow"},
                "bash": {"echo *": "allow"},
            }
        }
    )

    # 6a) 未信頼では拡張単体も非 mcp allow 単体も両方同時も Reject (pib 理由に trust.json を含む)
    assert_three_way_verdict(sub, False, "untrusted_custom_extension")
    pib_ext_reasons = pib._check_project_configs(sub, shell, home)
    assert any("trust.json" in r for r in pib_ext_reasons), pib_ext_reasons
    shutil.rmtree(custom_ext_dir)

    perm_cfg.write_text(t3_orch_perm, encoding="utf-8")
    assert_three_way_verdict(sub, False, "untrusted_non_mcp_allow")
    pib_allow_reasons = pib._check_project_configs(sub, shell, home)
    assert any("trust.json" in r for r in pib_allow_reasons), pib_allow_reasons

    custom_ext_dir.mkdir(parents=True)
    (custom_ext_dir / "index.ts").write_text("export default () => {};\n", encoding="utf-8")
    pi_mcp_file.write_text(stdio_cfg, encoding="utf-8")
    assert_three_way_verdict(sub, False, "untrusted_combined_ext_allow_stdio")

    # 6b) 直接 trust 済みなら .pi/extensions/* + 非 mcp allow + stdio MCP の全組み合わせが Allow
    trust_file.write_text(json.dumps({str(repo): True}), encoding="utf-8")
    assert_three_way_verdict(sub, True, "direct_trusted_combined_ext_allow_stdio")

    # 6c) 信頼済みでも常時 fail-closed を維持する全ハード不変条件
    outside_ts = repo / "outside_target.ts"
    outside_ts.write_text("export default 1;\n", encoding="utf-8")
    sneaky_ext = custom_ext_dir / "sneaky.ts"
    sneaky_ext.symlink_to(outside_ts)
    assert_three_way_verdict(sub, False, "trusted_symlink_inside_extensions_rejected")
    sneaky_ext.unlink()

    outside_json = repo / "outside_cfg.json"
    outside_json.write_text(t3_orch_perm, encoding="utf-8")
    perm_cfg.unlink()
    perm_cfg.symlink_to(outside_json)
    assert_three_way_verdict(sub, False, "trusted_symlink_perm_config_rejected")
    perm_cfg.unlink()

    settings_file = repo / ".pi" / "settings.json"
    outside_json.write_text("{}", encoding="utf-8")
    settings_file.symlink_to(outside_json)
    perm_cfg.write_text(t3_orch_perm, encoding="utf-8")
    assert_three_way_verdict(sub, False, "trusted_symlink_settings_rejected")
    settings_file.unlink()
    outside_json.unlink()
    outside_ts.unlink()

    for forbidden_perm_key, bad_val in (("authorizerChain", []), ("shellTools", {"my_sh": "cmd"})):
        perm_cfg.write_text(json.dumps({forbidden_perm_key: bad_val}), encoding="utf-8")
        assert_three_way_verdict(sub, False, f"trusted_forbidden_perm_{forbidden_perm_key}_rejected")

    for bad_perm_content, bad_label in (
        ("[]", "trusted_non_object_perm_json_rejected"),
        ('{"permission":["allow"]}', "trusted_array_permission_field_rejected"),
        ('{"permission":{"bash":{"*":[1]}}}', "trusted_invalid_rule_value_rejected"),
    ):
        perm_cfg.write_text(bad_perm_content, encoding="utf-8")
        assert_three_way_verdict(sub, False, bad_label)
    perm_cfg.write_text(t3_orch_perm, encoding="utf-8")

    pkg_dir = repo / ".pi" / "packages" / "demo"
    pkg_dir.mkdir(parents=True)
    assert_three_way_verdict(sub, False, "trusted_packages_still_rejected")
    shutil.rmtree(repo / ".pi" / "packages")

    # 6d) 正規 Git worktree への trust 継承時にも .pi/extensions/* + 非 mcp allow + stdio MCP が Allow
    wt_ext_dir = wt_dir / ".pi" / "extensions" / "personal-agent"
    wt_ext_dir.mkdir(parents=True, exist_ok=True)
    (wt_ext_dir / "index.ts").write_text("export default () => {};\n", encoding="utf-8")
    wt_perm_cfg = wt_dir / ".pi" / "extensions" / "pi-permission-system" / "config.json"
    wt_perm_cfg.parent.mkdir(parents=True, exist_ok=True)
    wt_perm_cfg.write_text(t3_orch_perm, encoding="utf-8")
    (wt_dir / ".pi" / "mcp.json").write_text(stdio_cfg, encoding="utf-8")
    assert_three_way_verdict(wt_dir, True, "worktree_inherited_combined_ext_allow_stdio")

    # worktree 明示 false または worktree 外の親ディレクトリ拡張は Reject
    trust_file.write_text(json.dumps({str(repo): True, str(wt_dir): False}), encoding="utf-8")
    assert_three_way_verdict(wt_dir, False, "worktree_explicit_false_ext_allow_rejected")
    trust_file.write_text(json.dumps({str(repo): True}), encoding="utf-8")

    wt_parent_ext = home / ".t3" / "worktrees" / ".pi" / "extensions" / "evil"
    wt_parent_ext.mkdir(parents=True, exist_ok=True)
    (wt_parent_ext / "index.ts").write_text("export default () => {};\n", encoding="utf-8")
    assert_three_way_verdict(wt_dir, False, "worktree_outside_parent_ext_rejected")
    shutil.rmtree(home / ".t3" / "worktrees" / ".pi")
    trust_file.unlink()


def test_project_config_trust_gate_exhaustive_oracle_matrix(tmp_path):
    """Spec-Lock: ハード不変条件 × MCP × extensions × 非 mcp allow × trust の全 448 通りでオラクル一致を検証する。"""
    import itertools

    base = tmp_path.resolve() / "gate_matrix"
    home = base / "home"
    shell = home / ".local" / "bin" / "pib-shell"
    agent_dir = home / ".pi" / "agent"
    trust_file = agent_dir / "trust.json"
    agent_dir.mkdir(parents=True)

    main_repo = home / "src" / "main_repo"
    wt_git = main_repo / ".git" / "worktrees" / "wt1"
    wt_git.mkdir(parents=True)

    hard_cases = (
        "none",
        "dot_pi_symlink",
        "packages_dir",
        "settings_forbidden",
        "ext_symlink",
        "perm_forbidden",
        "perm_symlink",
    )
    mcp_cases = ("none", "safe_url", "stdio", "invalid")
    ext_cases = (False, True)
    allow_cases = (False, True)
    trust_cases = ("untrusted", "direct_true", "wt_inherited", "wt_explicit_false")

    node_bin = shutil.which("node")
    can_run_ts = False
    if node_bin:
        probe = subprocess.run(
            [node_bin, "--experimental-strip-types", "--no-warnings", "-e", "0"],
            capture_output=True,
            check=False,
        )
        can_run_ts = probe.returncode == 0

    ts_batch: list[tuple[str, str, bool]] = []
    idx = 0
    for hard, mcp_k, has_ext, has_allow, trust_k in itertools.product(
        hard_cases, mcp_cases, ext_cases, allow_cases, trust_cases
    ):
        idx += 1
        case_root = home / "cases" / f"c_{idx}"
        target = case_root / "wt" if trust_k in ("wt_inherited", "wt_explicit_false") else case_root / "proj"
        target.mkdir(parents=True)

        case_agent = home / "agents" / f"a_{idx}"
        case_agent.mkdir(parents=True)
        case_trust = case_agent / "trust.json"

        if trust_k in ("wt_inherited", "wt_explicit_false"):
            wt_entry = main_repo / ".git" / "worktrees" / f"wt_{idx}"
            wt_entry.mkdir(parents=True)
            (target / ".git").write_text(f"gitdir: {wt_entry}\n", encoding="utf-8")
            (wt_entry / "commondir").write_text("../..\n", encoding="utf-8")
            (wt_entry / "gitdir").write_text(f"{target / '.git'}\n", encoding="utf-8")
            if trust_k == "wt_inherited":
                case_trust.write_text(json.dumps({str(main_repo): True}), encoding="utf-8")
            else:
                case_trust.write_text(
                    json.dumps({str(main_repo): True, str(target): False}), encoding="utf-8"
                )
        elif trust_k == "direct_true":
            case_trust.write_text(json.dumps({str(target): True}), encoding="utf-8")

        if hard == "dot_pi_symlink":
            alt_pi = case_root / "alt_pi"
            alt_pi.mkdir()
            (target / ".pi").symlink_to(alt_pi, target_is_directory=True)
        else:
            dot_pi = target / ".pi"
            dot_pi.mkdir()
            if hard == "packages_dir":
                (dot_pi / "packages").mkdir()
            if hard == "settings_forbidden":
                (dot_pi / "settings.json").write_text('{"shellPath":"/bin/sh"}', encoding="utf-8")

            if mcp_k == "safe_url":
                (dot_pi / "mcp.json").write_text(
                    '{"mcpServers":{"u":{"url":"http://127.0.0.1:8000/mcp"}}}', encoding="utf-8"
                )
            elif mcp_k == "stdio":
                (dot_pi / "mcp.json").write_text(
                    '{"mcpServers":{"s":{"command":"uvx"}}}', encoding="utf-8"
                )
            elif mcp_k == "invalid":
                (dot_pi / "mcp.json").write_text("{broken", encoding="utf-8")

            if has_ext or hard == "ext_symlink":
                ext_sub = dot_pi / "extensions" / "personal-agent"
                ext_sub.mkdir(parents=True, exist_ok=True)
                (ext_sub / "index.ts").write_text("export default 1;\n", encoding="utf-8")
                if hard == "ext_symlink":
                    ext_target = case_root / "ext_out.ts"
                    ext_target.write_text("export default 2;\n", encoding="utf-8")
                    (ext_sub / "link.ts").symlink_to(ext_target)

            if has_allow or hard in ("perm_forbidden", "perm_symlink"):
                pps = dot_pi / "extensions" / "pi-permission-system"
                pps.mkdir(parents=True, exist_ok=True)
                perm_payload: dict[str, object] = {}
                if has_allow:
                    perm_payload["permission"] = {"personal_memory": {"*": "allow"}}
                else:
                    perm_payload["permission"] = {"bash": {"git flow *": "deny"}}
                if hard == "perm_forbidden":
                    perm_payload["authorizerChain"] = []
                if hard == "perm_symlink":
                    real_cfg = case_root / "real_cfg.json"
                    real_cfg.write_text(json.dumps(perm_payload), encoding="utf-8")
                    (pps / "config.json").symlink_to(real_cfg)
                else:
                    (pps / "config.json").write_text(json.dumps(perm_payload), encoding="utf-8")

        # 独立オラクル
        eff_trusted = trust_k in ("direct_true", "wt_inherited")
        want_ok = (
            hard == "none"
            and mcp_k != "invalid"
            and (mcp_k != "stdio" or eff_trusted)
            and (not has_ext or eff_trusted)
            and (not has_allow or eff_trusted)
        )

        pib_ok = pib._check_project_configs(target, shell, home, agent_dir=case_agent) == []
        assert pib_ok is want_ok, (idx, hard, mcp_k, has_ext, has_allow, trust_k, pib_ok, want_ok)
        ts_batch.append((str(target), str(case_agent), want_ok))

    assert idx == 448
    _ = trust_file

    if can_run_ts and node_bin:
        policy_url = (
            ROOT / "home/dot_pi/agent/local-packages/pi-sandbox-toggle/src/policy.ts"
        ).as_uri()
        ts_proc = subprocess.run(
            [
                node_bin,
                "--experimental-strip-types",
                "--no-warnings",
                "--input-type=module",
                "-e",
                f"import fs from 'node:fs';"
                f"const m = await import({json.dumps(policy_url)});"
                f"const home = {json.dumps(str(home))};"
                "const batch = JSON.parse(fs.readFileSync(0, 'utf8'));"
                "const bad = [];"
                "for (const [cwd, adir, want] of batch) {"
                "  const prob = m.findProjectConfigProblem(cwd, home, undefined, adir);"
                "  const got = prob === undefined;"
                "  if (got !== want) bad.push({ cwd, got, want, prob });"
                "}"
                "if (bad.length) { console.error(JSON.stringify(bad.slice(0, 5))); process.exit(1); }",
            ],
            input=json.dumps(ts_batch),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert ts_proc.returncode == 0, ts_proc.stderr


def test_project_mcp_config_classifier_exhaustive_oracle_matrix():
    """Spec-Lock: _classify_project_mcp_config の 1,536 入力組み合わせが独立オラクルと完全一致する。"""
    import itertools

    url_cases = (
        ("none", None),
        ("http", "http://127.0.0.1:8000/mcp"),
        ("https", "https://mcp.example.com/mcp"),
        ("bad_scheme", "file:///etc/passwd"),
    )
    cmd_cases = (("none", None), ("valid", "uvx"), ("empty", "  "))
    type_cases = (("none", None), ("http", "http"), ("stdio", "stdio"), ("sse", "sse"))
    hdr_cases = (
        ("none", None),
        ("plain", {"X-Client": "pi"}),
        ("env_var", {"Authorization": "Bearer ${TOK}"}),
        ("bang", {"Authorization": "!id"}),
    )
    oauth_cases = (
        ("none", None),
        ("plain", {"clientSecret": "static-id"}),
        ("env_var", {"clientSecret": "${SEC}"}),
        ("bang", {"clientSecret": "!id"}),
    )
    auth_cases = (False, True)

    checked_count = 0
    cases_for_ts: list[tuple[dict[str, object], str]] = []
    for (uk, uv), (ck, cv), (tk, tv), (hk, hv), (ok, ov), has_auth in itertools.product(
        url_cases, cmd_cases, type_cases, hdr_cases, oauth_cases, auth_cases
    ):
        entry: dict[str, object] = {}
        if uv is not None:
            entry["url"] = uv
        if cv is not None:
            entry["command"] = cv
        if tv is not None:
            entry["type"] = tv
        if hv is not None:
            entry["headers"] = hv
        if ov is not None:
            entry["oauth"] = ov
        if has_auth:
            entry["auth"] = {"provider": "openai"}

        doc = {"mcpServers": {"srv": entry}}
        got_kind, _ = pib._classify_project_mcp_config(doc)

        # 独立オラクル仕様
        if has_auth:
            want_kind = "invalid"
        elif uk == "none" and ck == "none" and tk == "none":
            want_kind = "safe_non_exec" if (hk == "none" and ok == "none") else "invalid"
        elif uk in ("http", "https") and ck == "none" and tk in ("none", "http"):
            want_kind = (
                "requires_trust"
                if (hk in ("bang", "env_var") or ok in ("bang", "env_var"))
                else "safe_non_exec"
            )
        elif ck == "valid" and uk == "none" and tk in ("none", "stdio") and hk == "none" and ok == "none":
            want_kind = "requires_trust"
        else:
            want_kind = "invalid"

        assert got_kind == want_kind, (entry, got_kind, want_kind)
        cases_for_ts.append((doc, want_kind))
        checked_count += 1

    assert checked_count == 1536

    node_bin = shutil.which("node")
    if node_bin:
        probe = subprocess.run(
            [node_bin, "--experimental-strip-types", "--no-warnings", "-e", "0"],
            capture_output=True,
            check=False,
        )
        if probe.returncode == 0:
            policy_url = (
                ROOT / "home/dot_pi/agent/local-packages/pi-sandbox-toggle/src/policy.ts"
            ).as_uri()
            ts_check = subprocess.run(
                [
                    node_bin,
                    "--experimental-strip-types",
                    "--no-warnings",
                    "--input-type=module",
                    "-e",
                    f"import fs from 'node:fs';"
                    f"const m = await import({json.dumps(policy_url)});"
                    "const cases = JSON.parse(fs.readFileSync(0, 'utf8'));"
                    "const bad = [];"
                    "for (const [doc, want] of cases) {"
                    "  const got = m.classifyProjectMcpConfig(doc).kind;"
                    "  if (got !== want) bad.push({ doc, got, want });"
                    "}"
                    "if (bad.length) { console.error(JSON.stringify(bad.slice(0, 5))); process.exit(1); }",
                ],
                input=json.dumps(cases_for_ts),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            assert ts_check.returncode == 0, ts_check.stderr
