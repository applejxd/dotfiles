"""実機で踏んだ 4 件の不具合に対する回帰テスト。

いずれも「描画結果を見れば分かるのに、検査していなかったので通り抜けた」もの。
詳細な経緯は docs/change/closed/0008-raspi-branching.md を参照。

1. Raspberry Pi の判定が `/etc/rpi-issue` だけで、実機 (Ubuntu for Raspberry Pi)
   に当たらなかった
2. 判定を `chezmoi.toml` の `[data]` に置いたため、`chezmoi update` では
   更新されず分岐が発動しなかった
3. `all_compile` の範囲が広すぎて ruby までソースビルドになった
4. Go テンプレートのコメント内に `*/` を書いて描画が壊れた
   (`.chezmoi.toml.tmpl` は lint の除外対象なので検出されなかった)

**ホスト非依存にすること。** `is-raspi` は `/proc/device-tree/model` などを
`stat` するので、Raspberry Pi 上でこのテストを走らせると自動判定は常に true に
なる。データ上書き (`is_raspi`) は `stat` より先に短絡するので、どのホストでも
決定的に判定できる。自動判定に頼る否定ケースだけ、Pi 実機ではスキップする。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / "home"
IGNORE_TEMPLATE = HOME / ".chezmoiignore.tmpl"
CONFIG_TEMPLATE = HOME / ".chezmoi.toml.tmpl"
MISE_TEMPLATE = HOME / "dot_config" / "mise" / "config.toml.tmpl"
IS_RASPI_TEMPLATE = HOME / ".chezmoitemplates" / "is-raspi"
IS_HEADLESS_TEMPLATE = HOME / ".chezmoitemplates" / "is-headless"
UBUNTU_121_TEMPLATE = HOME / ".chezmoiscripts" / "100_linux" / "run_once_after_121_ubuntu.sh.tmpl"

# このホスト自身が Raspberry Pi だと、自動判定の否定ケースが成立しない
HOST_LOOKS_LIKE_PI = (
    Path("/proc/device-tree/model").exists() or Path("/etc/rpi-issue").exists()
)
skip_on_pi = pytest.mark.skipif(
    HOST_LOOKS_LIKE_PI,
    reason="実機が Raspberry Pi だと自動判定が true になり否定ケースを検証できない",
)


def chezmoi_bin() -> str:
    chezmoi = shutil.which("chezmoi")
    if chezmoi is None:
        pytest.skip("chezmoi is not installed")
    return chezmoi


def context(
    *,
    os_name: str = "linux",
    username: str = "applejxd",
    osrelease: str = "6.8.0-45-generic",
    is_raspi: bool | None = None,
    headless: bool | None = None,
    no_sudo: bool | None = None,
    home: str = "/home/applejxd",
) -> dict:
    """描画コンテキストを組み立てる。`is_raspi` / `headless` / `no_sudo` は None なら鍵ごと省く。"""
    data: dict = {
        "chezmoi": {
            "os": os_name,
            "username": username,
            "homeDir": home,
            "kernel": {"osrelease": osrelease},
        }
    }
    if is_raspi is not None:
        data["is_raspi"] = is_raspi
    if headless is not None:
        data["headless"] = headless
    if no_sudo is not None:
        data["no_sudo"] = no_sudo
    return data


def render(template: Path, ctx: dict) -> str:
    """`with ... | fromJson` で文脈を丸ごと差し替えて描画する。

    `--override-data` だと実ホストのデータが混ざり、判定がホスト依存になる。
    環境変数 `CHEZMOI_HEADLESS` も外して、実行者の環境に左右されないようにする。
    """
    source = (
        "{{ with "
        + json.dumps(json.dumps(ctx))
        + " | fromJson }}\n"
        + template.read_text(encoding="utf-8-sig")
        + "\n{{ end }}"
    )
    env = dict(os.environ)
    env.pop("CHEZMOI_HEADLESS", None)
    result = subprocess.run(
        [chezmoi_bin(), "--source", str(ROOT), "execute-template", "--skip-secrets"],
        input=source,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    assert result.returncode == 0, f"描画に失敗した:\n{result.stderr}"
    return result.stdout


def detect(ctx: dict) -> bool:
    """`is-raspi` 単体を評価する。"""
    probe = '{{ includeTemplate "is-raspi" . }}'
    source = (
        "{{ with " + json.dumps(json.dumps(ctx)) + " | fromJson }}" + probe + "{{ end }}"
    )
    result = subprocess.run(
        [chezmoi_bin(), "--source", str(ROOT), "execute-template"],
        input=source,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, f"描画に失敗した:\n{result.stderr}"
    return result.stdout.strip() == "true"


def detect_headless(ctx: dict, *, env_extra: dict[str, str] | None = None) -> bool:
    """`is-headless` 単体を評価する。"""
    probe = '{{ includeTemplate "is-headless" . }}'
    source = (
        "{{ with " + json.dumps(json.dumps(ctx)) + " | fromJson }}" + probe + "{{ end }}"
    )
    env = dict(os.environ)
    env.pop("CHEZMOI_HEADLESS", None)
    if env_extra:
        env.update(env_extra)
    result = subprocess.run(
        [chezmoi_bin(), "--source", str(ROOT), "execute-template"],
        input=source,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    assert result.returncode == 0, f"描画に失敗した:\n{result.stderr}"
    return result.stdout.strip() == "true"


# ---------------------------------------------------------------------------
# 事故 1: Raspberry Pi の判定
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("label", "osrelease"),
    [
        # 実機。Ubuntu for Raspberry Pi は -raspi フレーバー。
        # /etc/rpi-issue を持たないので、これを拾えないと判定が外れる
        ("Ubuntu for Raspberry Pi", "5.15.0-1034-raspi"),
        ("Ubuntu for Raspberry Pi (新)", "6.8.0-1021-raspi"),
        # Raspberry Pi OS は +rpt-rpi- を含む
        ("Raspberry Pi OS 64bit", "6.12.34+rpt-rpi-2712"),
        ("Raspberry Pi OS (別モデル)", "6.6.51+rpt-rpi-v8"),
    ],
)
def test_kernel_name_identifies_raspberry_pi(label, osrelease):
    """カーネル名だけで Raspberry Pi と判定できる。

    当初は `/etc/rpi-issue` だけを見ており、Raspberry Pi OS 専用の
    このファイルを持たない実機 (Ubuntu for Raspberry Pi) で判定が外れた。
    """
    assert detect(context(osrelease=osrelease)) is True, f"{label} を拾えていない"


@skip_on_pi
@pytest.mark.parametrize(
    "osrelease",
    [
        "6.8.0-45-generic",  # 素の Ubuntu
        "6.6.87.2-microsoft-standard-WSL2",  # WSL2
        "6.1.0-18-amd64",  # Debian
    ],
)
def test_ordinary_linux_is_not_raspberry_pi(osrelease):
    """Raspberry Pi でない Linux を誤検出しない。"""
    assert detect(context(osrelease=osrelease)) is False


@skip_on_pi
@pytest.mark.parametrize("os_name", ["darwin", "windows"])
def test_non_linux_is_never_raspberry_pi(os_name):
    """Linux 以外では判定に入らない (`.chezmoi.kernel` が無くても壊れない)。"""
    ctx = {"chezmoi": {"os": os_name, "username": "applejxd", "homeDir": "/home/x"}}
    assert detect(ctx) is False


@pytest.mark.parametrize("forced", [True, False])
def test_data_override_wins_over_detection(forced):
    """`is_raspi` を渡したら検出より優先する。

    テストと手動での強制に使う。`stat` より先に短絡するので、
    どのホストで走らせても結果が変わらない。
    """
    # 検出が真になるカーネル名を渡しても、上書きが勝つ
    assert detect(context(osrelease="6.8.0-1021-raspi", is_raspi=forced)) is forced


# ---------------------------------------------------------------------------
# 事故 2: 判定を [data] に置くと chezmoi update で更新されない
# ---------------------------------------------------------------------------


def test_config_template_does_not_emit_is_raspi(tmp_path):
    """既存 `[data]` が無い初回 `chezmoi init` で `is_raspi` を自動発行しない。

    `[data]` へ置くと値が書かれるのは `chezmoi init` のときだけで、
    普段使う `chezmoi update` では更新されない。実機ではこれで分岐が
    1 つも発動しなかった。判定は `.chezmoitemplates/is-raspi` が単一ソース。
    （既存の `[data]` に利用者が手動設定した `is_raspi` を `init` で温存する挙動は
    `test/test_chezmoi_templates.py` で別途検証する。ここではホストの実 `chezmoi.toml` に
    左右されないよう空の `--config` を渡す。）
    """
    empty_config = tmp_path / "chezmoi.toml"
    empty_config.write_text("", encoding="utf-8")
    result = subprocess.run(
        [
            chezmoi_bin(),
            "--source",
            str(ROOT),
            "--config",
            str(empty_config),
            "execute-template",
            "--init",
        ],
        input=CONFIG_TEMPLATE.read_text(encoding="utf-8-sig"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "is_raspi" not in result.stdout


def test_detection_lives_in_shared_template():
    """判定の実体が共有テンプレート側にある。"""
    body = IS_RASPI_TEMPLATE.read_text(encoding="utf-8")
    for marker in ("/proc/device-tree/model", "raspi", "-rpi-", "/etc/rpi-issue"):
        assert marker in body, f"{marker} を見ていない"


def test_detection_works_without_any_config_data():
    """設定データが一切無くても判定できる。

    これが「`chezmoi update` だけで効く」ことの本体。`[data]` に依存すると
    `chezmoi init` を通すまで値が現れず、実機では分岐が 1 つも発動しなかった。
    ここで渡す文脈に `is_raspi` は入っていない。
    """
    assert detect(context(osrelease="6.8.0-1021-raspi")) is True


def test_no_template_depends_on_is_raspi_data():
    """`is_raspi` をデータとして直接読むテンプレートを増やさない。

    参照側が `.is_raspi` を直に見ると、また `chezmoi init` 依存に戻る。
    分岐したいテンプレートは必ず `includeTemplate "is-raspi"` を通す。
    上書き用の鍵を解釈してよいのは共有テンプレートだけ。
    """
    offenders = []
    for path in sorted(HOME.rglob("*.tmpl")):
        if "is_raspi" in path.read_text(encoding="utf-8-sig"):
            offenders.append(path.relative_to(HOME).as_posix())
    assert offenders == [], (
        "`.is_raspi` を直接読んでいる。includeTemplate \"is-raspi\" を使うこと: "
        + ", ".join(offenders)
    )


def test_branching_templates_go_through_shared_template():
    """raspi / headless 分岐を持つテンプレートが共有テンプレート経由になっている。"""
    assert 'includeTemplate "is-raspi"' in MISE_TEMPLATE.read_text(encoding="utf-8-sig")
    assert 'includeTemplate "is-headless"' in IGNORE_TEMPLATE.read_text(encoding="utf-8-sig")
    body_121 = UBUNTU_121_TEMPLATE.read_text(encoding="utf-8-sig")
    assert 'includeTemplate "is-raspi"' in body_121
    assert 'includeTemplate "is-headless"' in body_121


def test_no_template_depends_on_headless_data_directly():
    """`headless` をデータとして直接読むテンプレートを増やさない (必ず includeTemplate "is-headless" 経由)。"""
    offenders = []
    for path in sorted(HOME.rglob("*.tmpl")):
        text = path.read_text(encoding="utf-8-sig")
        if re.search(r"(?:hasKey\s+\.\s+\"headless\"|\.\s*headless\b)", text):
            offenders.append(path.relative_to(HOME).as_posix())
    assert offenders == [], (
        '`.headless` を直接読んでいる。includeTemplate "is-headless" を使うこと: '
        + ", ".join(offenders)
    )


# ---------------------------------------------------------------------------
# 事故 3: all_compile の範囲が広すぎた
# ---------------------------------------------------------------------------


def test_mise_never_uses_all_compile():
    """`all_compile` は使わない。

    「全言語でプリコンパイル済みバイナリを使わない」設定で、目的の
    Tkinter (Python) に対して範囲が広すぎる。実機では ruby がソース
    ビルドになり 956 秒かけて失敗し、apply が停止した。

    生文字列ではなくキーを見る (「使わない理由」をコメントに書くため)。
    """
    for is_raspi in (True, False):
        settings = tomllib.loads(render(MISE_TEMPLATE, context(is_raspi=is_raspi)))
        assert "all_compile" not in settings.get("settings", {})


def test_mise_compiles_python_only_off_raspi():
    """Raspberry Pi 以外では Python だけソースビルドにする。"""
    rendered = render(MISE_TEMPLATE, context(is_raspi=False))
    config = tomllib.loads(rendered)
    assert config["settings"]["python"]["compile"] is True
    assert "ruby" not in config["settings"]


def test_mise_keeps_ruby_prebuilt_on_raspi():
    """Raspberry Pi では ruby をプレビルド限定にする。

    mise は既定で jdx/ruby のプレビルド (arm64 Linux 向けもある) を使い、
    無いときだけ ruby-build へ落ちる。Pi でそこへ落ちると十数分かけてから
    失敗するので、`compile = false` で即エラーにする。
    """
    rendered = render(MISE_TEMPLATE, context(is_raspi=True))
    config = tomllib.loads(rendered)
    assert config["settings"]["ruby"]["compile"] is False
    assert "python" not in config["settings"]


@pytest.mark.parametrize("is_raspi", [True, False])
def test_mise_declares_ruby_everywhere(is_raspi):
    """ruby と tmuxinator は Raspberry Pi でも宣言する。

    一度「Pi では ruby を外す」と判断したが、プレビルドが存在すると
    分かったので撤回した。再発すると tmuxinator の設定だけ配られて
    本体が無い状態になる。
    """
    config = tomllib.loads(render(MISE_TEMPLATE, context(is_raspi=is_raspi)))
    assert config["tools"]["ruby"] == "latest"
    assert config["tools"]["gem:tmuxinator"] == "latest"


def test_mise_drops_gpu_tool_on_raspi():
    """NVIDIA GPU 前提のツールは Raspberry Pi で宣言しない。"""
    assert "nvitop" not in render(MISE_TEMPLATE, context(is_raspi=True))
    assert "nvitop" in render(MISE_TEMPLATE, context(is_raspi=False))


GIT_FLOW_NEXT = "github:gittower/git-flow-next"


@pytest.mark.parametrize(
    ("os_name", "platform", "asset"),
    [
        ("linux", "linux-x64", "git-flow-next-v*-linux-amd64.tar.gz"),
        ("linux", "linux-arm64", "git-flow-next-v*-linux-arm64.tar.gz"),
        ("windows", "windows-x64", "git-flow-next-v*-windows-amd64.zip"),
    ],
)
def test_mise_pins_git_flow_next_with_checksum(os_name, platform, asset):
    """git flow (git-flow-next) は Linux・Windows で、版とチェックサムを固定して入れる。

    チェックサムは公式の Releases の checksums.txt の値。platforms に載せ忘れると、
    その OS では検証なしで入る (mise は platforms が無いと、チェックサムを見ない)。
    """
    config = tomllib.loads(render(MISE_TEMPLATE, context(os_name=os_name, is_raspi=False)))
    tool = config["tools"][GIT_FLOW_NEXT]
    assert tool["version"] == "2.1.0"
    entry = tool["platforms"][platform]
    assert entry["asset_pattern"] == asset
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", entry["checksum"])


def test_mise_does_not_declare_git_flow_next_on_macos():
    """macOS は未確認なので宣言しない (確認したら、この試験と宣言を足す)。"""
    config = tomllib.loads(render(MISE_TEMPLATE, context(os_name="darwin", is_raspi=False)))
    assert GIT_FLOW_NEXT not in config["tools"]


# ---------------------------------------------------------------------------
# 事故 4: テンプレートが描画できない (lint の除外対象で気づけなかった)
# ---------------------------------------------------------------------------


def test_config_template_renders_as_valid_toml():
    """`.chezmoi.toml.tmpl` が描画でき、TOML として読める。

    このファイルは `lint_templates.py` の除外対象なので、壊れても lint では
    捕まらない。実際にコメント内の `*/` が Go テンプレートのコメントを
    早期終了させ、`comment ends before closing delimiter` で落ちた。
    """
    result = subprocess.run(
        [chezmoi_bin(), "--source", str(ROOT), "execute-template", "--init"],
        input=CONFIG_TEMPLATE.read_text(encoding="utf-8-sig"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    tomllib.loads(result.stdout)


@pytest.mark.parametrize("template", [IGNORE_TEMPLATE, CONFIG_TEMPLATE])
def test_template_comments_have_no_closing_delimiter(template):
    """Go テンプレートのコメント内に `*/` を置かない。

    `{{/* ... */}}` の中に `**/etc/...` のような `*/` があると、そこで
    コメントが閉じて残りが構文エラーになる。
    """
    body = template.read_text(encoding="utf-8-sig")
    for block in body.split("{{- /*")[1:]:
        comment = block.split("*/")[0]
        assert "*" not in comment.replace("**", "") or "/" not in comment, (
            f"{template.name} のコメントに `*/` が入りかけている"
        )


# ---------------------------------------------------------------------------
# 分岐の帰結: Raspberry Pi で何を展開しないか
# ---------------------------------------------------------------------------

RASPI_EXCLUDED = (
    ".chezmoiscripts/100_linux/110_native/",
    ".config/i3/",
    ".config/polybar/",
    ".Xmodmap",
    ".xsession",
    ".xsessionrc",
)


def ignore_entries(ctx: dict) -> set[str]:
    return {
        line.strip()
        for line in render(IGNORE_TEMPLATE, ctx).splitlines()
        if line.strip() and not line.strip().startswith("#")
    }


@pytest.mark.parametrize("target", RASPI_EXCLUDED)
def test_raspi_excludes_gui_assets(target):
    """ヘッドレスの Raspberry Pi に GUI 資産と VS Code を配らない。"""
    assert target in ignore_entries(context(is_raspi=True))


@pytest.mark.parametrize("target", RASPI_EXCLUDED)
def test_ordinary_linux_keeps_gui_assets(target):
    """Raspberry Pi 以外の Desktop Linux（sudo あり・headless=False）では従来どおり配る。

    Windows runner のように PATH に sudo が無く GUI 痕跡も無いホストでは no-sudo / is-headless が
    自動発動するため、sudo あり (no_sudo=False) かつ Desktop (headless=False) を明示してホスト非依存にする。
    """
    assert target not in ignore_entries(context(is_raspi=False, headless=False, no_sudo=False))


@pytest.mark.parametrize("target", RASPI_EXCLUDED)
def test_x86_headless_linux_excludes_gui_assets(target):
    """x86_64 のヘッドレス Linux (Ubuntu Server 等、is_raspi=False, headless=True) でも GUI 資産と VS Code を配らない。"""
    assert target in ignore_entries(context(is_raspi=False, headless=True, no_sudo=False))


def test_is_headless_detection_rules_and_overrides():
    """is-headless は [data] headless > 環境変数 > is-raspi > 非WSL自動判定 の順で決まる。"""
    # [data] の headless が最優先 (raspi 上でも false で上書き可能)
    assert detect_headless(context(is_raspi=True, headless=False)) is False
    assert detect_headless(context(is_raspi=False, headless=True)) is True

    # 環境変数 CHEZMOI_HEADLESS
    assert detect_headless(context(is_raspi=False), env_extra={"CHEZMOI_HEADLESS": "1"}) is True
    assert detect_headless(context(is_raspi=True), env_extra={"CHEZMOI_HEADLESS": "0"}) is False

    # is-raspi=True は自動的に headless=True
    assert detect_headless(context(is_raspi=True)) is True

    # WSL と非 Linux は自動判定では headless にならない
    assert (
        detect_headless(context(osrelease="6.6.87.2-microsoft-standard-WSL2", is_raspi=False))
        is False
    )
    for os_name in ("darwin", "windows"):
        ctx = {"chezmoi": {"os": os_name, "username": "applejxd", "homeDir": "/home/x"}}
        assert detect_headless(ctx) is False

    # ssh -X の DISPLAY や GPU ドライバ同梱の Xorg 単体で誤反転しないこと (静的痕跡のみ参照)
    body = IS_HEADLESS_TEMPLATE.read_text(encoding="utf-8")
    assert 'env "DISPLAY"' not in body
    assert 'env "WAYLAND_DISPLAY"' not in body
    assert 'lookPath "Xorg"' not in body
    assert 'stat "/.dockerenv"' in body
    assert 'stat "/run/.containerenv"' in body


def test_ubuntu_121_separates_headless_gui_from_raspi_low_ram():
    """x86_64 ヘッドレスでは GUI だけを省き、build tools・sandbox・AppArmor・ClamAV を維持し zram/earlyoom は入れない。"""
    # 1) x86_64 ヘッドレス (is_raspi=False, headless=True)
    x86_headless = render(
        UBUNTU_121_TEMPLATE, context(is_raspi=False, headless=True, no_sudo=False)
    )
    assert "xsel i3 rofi polybar lxappearance" not in x86_headless
    assert "systemctl --user mask xdg-desktop-portal-gnome" not in x86_headless
    assert "xdg-user-dirs-update" not in x86_headless
    assert "zram-tools earlyoom" not in x86_headless
    assert "bubblewrap slirp4netns" in x86_headless
    assert "t3-chrome-headless-shell" in x86_headless
    assert "clamav clamav-daemon" in x86_headless
    assert "clang clang-tidy" in x86_headless

    # 2) Raspberry Pi (is_raspi=True, headless 未指定 → 自動的に headless=True)
    raspi_out = render(UBUNTU_121_TEMPLATE, context(is_raspi=True, no_sudo=False))
    assert "xsel i3 rofi polybar lxappearance" not in raspi_out
    assert "systemctl --user mask xdg-desktop-portal-gnome" not in raspi_out
    assert "zram-tools earlyoom" in raspi_out
    assert "clamav clamav-daemon" not in raspi_out
    assert "t3-chrome-headless-shell" in raspi_out

    # 3) Desktop Linux (is_raspi=False, headless=False)
    desktop_out = render(
        UBUNTU_121_TEMPLATE, context(is_raspi=False, headless=False, no_sudo=False)
    )
    assert "xsel i3 rofi polybar lxappearance" in desktop_out
    assert "systemctl --user mask xdg-desktop-portal-gnome" in desktop_out
    assert "zram-tools earlyoom" not in desktop_out
    assert "clamav clamav-daemon" in desktop_out


def test_wsl_script_is_excluded_on_native_linux():
    """WSL 専用スクリプトを native Linux で走らせない。

    無視パターンが `190_wsl.sh` と書かれていたがターゲット名は
    `120_wsl.sh` で、一致せず native Linux でも `/etc/wsl.conf` を
    書いていた。
    """
    entries = ignore_entries(context(is_raspi=False))
    assert ".chezmoiscripts/100_linux/120_wsl.sh" in entries


def test_harness_injects_is_raspi_after_init():
    """Docker のハーネスは Pi 扱いを init の後に注入する。

    前に注入すると `chezmoi init --force` が設定を作り直して消し、
    `raspi2204 apply` が Pi 以外の経路を検証したまま SUCCESS になる。
    """
    script = (ROOT / "test" / "run_chezmoi.sh").read_text(encoding="utf-8")
    init = script.index("init --force")
    call = script.index('if [ "${IS_RASPI}" = "1" ]; then\n    inject_is_raspi\nfi')
    assert init < call
    # bootstrap のフェーズ 2 も init --force するので、その後にも注入し直す
    second_init = script.index("init --force", init + 1)
    assert "inject_is_raspi" in script[second_init : script.index("apply", second_init)]
