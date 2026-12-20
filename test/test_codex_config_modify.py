"""`~/.codex/config.toml` の部分管理 (`modify_private_config.toml.py.tmpl`) の試験。

Codex はこのファイルへ自分でも書く ([projects] の信頼・[tui] の既読など) ので、全体は配らず、管理するキー・テーブルだけを
置き換える。守ることは次の 4 つで、いずれも実機の `chezmoi apply` を使わずに、描画した script の関数と子プロセスで確かめる。

1. 管理する設定が入る (廃止された `approval_policy = "untrusted"` を含む旧世代の設定が、起動できる形に直る)。
2. 管理の対象外の内容 (Codex が書いた表・利用者のキー・コメント) は変わらない。
3. 何度流しても同じ結果になる (apply のたびに差分が出ない)。
4. 壊れた入力は黙って壊さず、非ゼロで止まる。

2 と 3 は、入力を小スコープで全探索し乱択して確かめる。性質の検査は script の実装とは別に、辞書の仕様として書き直す
(行編集の誤りと検査が同じ誤りを共有しないため)。検査自体が空虚でないことは、実装を壊した版 (変異) で落ちることで確かめる。
see docs/spec/cli-management.md#codex-の設定
"""

from __future__ import annotations

import importlib.util
import itertools
import os
import random
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "home/dot_codex/modify_private_config.toml.py.tmpl"
# `.chezmoi.os` だけが差し込まれる (それ以外の template の式を足したら、この試験の描画も直す)
OS_EXPRESSION = re.compile(r'\{\{ if eq \.chezmoi\.os "windows" \}\}True\{\{ else \}\}False\{\{ end \}\}')

# 旧世代の `chezmoi-managed` ブロックで配られ、いまの Codex では起動できなくなった設定 (2026-12 の実機の写し。パスは仮名)
LEGACY_LINUX = """\
# chezmoi-managed:start
# see https://www.chezmoi.io/user-guide/manage-different-types-of-file/#manage-part-but-not-all-of-a-file

# コマンド実行を承認するかどうかをプロンプトで確認すべきタイミング
# - untrusted: 「信頼済み」でないコマンド（危険操作など）は実行前に都度承認を求める
approval_policy = "untrusted"

# 最も安全（必要時のみ緩める）
sandbox_mode = "read-only"
# Web から最新情報を取得
web_search = "live"
model_reasoning_effort = "medium"
# pragmatic: 目的達成のために必要なだけの推論を行う
personality = "pragmatic"
# chezmoi-managed:end

# chezmoi-managed:tables:start
# see https://developers.openai.com/codex/config-advanced#shell-environment-policy
[shell_environment_policy]
inherit = "core"
include_only = ["PATH","HOME","USER"]
exclude = ["AWS_*","AZURE_*","*TOKEN*","*SECRET*","*KEY*"]

[features]
multi_agent = true

[analytics]
enabled = false

[windows]
sandbox = "elevated"

[projects."/home/user"]
trust_level = "trusted"

[tui.model_availability_nux]
"gpt-5.6-sol" = 1
# chezmoi-managed:tables:end
"""
LEGACY_WINDOWS = LEGACY_LINUX.split("[projects.")[0] + "[tui]\nscreen_reader_detection_done = true\n# chezmoi-managed:tables:end\n"

# 管理の対象 (検査の側で書き直した仕様。script の定数とは別に持つ)
TOP_KEYS = {"approval_policy", "sandbox_mode", "web_search", "model_reasoning_effort"}
RETIRED_TOP = {"personality"}
OWNED_ROOTS = {"shell_environment_policy", "analytics", "windows"}
EXPECTED_TOP = {
    "approval_policy": "on-request",
    "sandbox_mode": "read-only",
    "web_search": "live",
    "model_reasoning_effort": "medium",
}
EXPECTED_ENV_FILTERS = {
    "PATH": "include",
    "HOME": "include",
    "USER": "include",
    "AWS_*": "exclude",
    "AZURE_*": "exclude",
    "*TOKEN*": "exclude",
    "*SECRET*": "exclude",
    "*KEY*": "exclude",
}


def load(os_name: str, directory: Path) -> ModuleType:
    """テンプレートの OS の式だけを差し込んで、script を module として読む。"""
    source = SCRIPT.read_text(encoding="utf-8")
    assert len(OS_EXPRESSION.findall(source)) == 1
    rendered = OS_EXPRESSION.sub("True" if os_name == "windows" else "False", source)
    assert "{{" not in rendered
    path = directory / f"codex_modify_{os_name}.py"
    path.write_text(rendered, encoding="utf-8")
    spec = importlib.util.spec_from_file_location(f"codex_modify_{os_name}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    module.SCRIPT_PATH = path
    return module


@pytest.fixture(scope="module")
def linux(tmp_path_factory) -> ModuleType:
    return load("linux", tmp_path_factory.mktemp("codex_linux"))


@pytest.fixture(scope="module")
def windows(tmp_path_factory) -> ModuleType:
    return load("windows", tmp_path_factory.mktemp("codex_windows"))


def without_owned(data: dict) -> dict:
    """管理の対象を除いた残り (検査の側の仕様)。"""
    rest = {k: v for k, v in data.items() if k not in TOP_KEYS | RETIRED_TOP | OWNED_ROOTS}
    features = rest.get("features")
    if isinstance(features, dict):
        trimmed = {k: v for k, v in features.items() if k != "multi_agent"}
        if trimmed:
            rest["features"] = trimmed
        else:
            del rest["features"]
    return rest


def comments_outside_markers(text: str) -> list[str]:
    """マーカー (`# chezmoi-managed:...start` から `...end`) の外にあるコメント行。文字列の中の行は想定しない (入力を選ぶ)。"""
    found: list[str] = []
    inside = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("# chezmoi-managed:") and stripped.endswith(":start"):
            inside = True
        elif stripped.startswith("# chezmoi-managed:") and stripped.endswith(":end"):
            inside = False
        elif stripped.startswith("#") and not inside:
            found.append(line.rstrip())
    return sorted(found)


def violations(
    module: ModuleType, text: str, *, is_windows: bool, count_markers: bool = True, check_comments: bool = True
) -> list[str]:
    """変換の結果が守るべき性質を破っていれば、その理由を返す。"""
    found: list[str] = []
    before = tomllib.loads(text)
    out = module.transform(text)
    after = tomllib.loads(out)
    for key, value in EXPECTED_TOP.items():
        if after.get(key) != value:
            found.append(f"{key} が管理の値でない: {after.get(key)!r}")
    if after.get("shell_environment_policy") != {"inherit": "core", "filters": EXPECTED_ENV_FILTERS}:
        found.append("shell_environment_policy が管理の値でない")
    if after.get("analytics") != {"enabled": False}:
        found.append("analytics が管理の値でない")
    if ("windows" in after) != is_windows or (is_windows and after["windows"] != {"sandbox": "elevated"}):
        found.append("windows の有無・値が OS と合わない")
    if "personality" in after or "multi_agent" in after.get("features", {}):
        found.append("廃止したキーが残った")
    if without_owned(before) != without_owned(after):
        found.append("管理の対象外の内容が変わった")
    if check_comments and comments_outside_markers(text) != comments_outside_markers(out):
        found.append("管理の対象外のコメントが変わった")
    if module.transform(out) != out:
        found.append("冪等でない")
    for marker in (module.TOP_START, module.TOP_END, module.TABLES_START, module.TABLES_END):
        if count_markers and out.count(marker + "\n") != 1:
            found.append(f"マーカーが 1 つでない: {marker}")
    return found


# --- 旧世代の実機の設定を直す ---


@pytest.mark.parametrize("os_name", ["linux", "windows"])
def test_legacy_config_is_migrated_and_codex_owned_tables_are_kept(os_name, linux, windows):
    module = windows if os_name == "windows" else linux
    legacy = LEGACY_WINDOWS if os_name == "windows" else LEGACY_LINUX
    out = module.transform(legacy)
    data = tomllib.loads(out)

    assert violations(module, legacy, is_windows=os_name == "windows") == []
    # 廃止された値は、コメント以外のどこにも残らない
    assert "untrusted" not in re.sub(r"(?m)^\s*#.*$", "", out)
    assert "include_only" not in out and "personality" not in data
    # Codex が自分で書いた表は消えない (旧世代はこれを管理ブロックの中に抱えていた)
    if os_name == "linux":
        assert data["projects"] == {"/home/user": {"trust_level": "trusted"}}
        assert data["tui"] == {"model_availability_nux": {"gpt-5.6-sol": 1}}
        assert "windows" not in data
    else:
        assert data["tui"] == {"screen_reader_detection_done": True}
        assert data["windows"] == {"sandbox": "elevated"}


def test_empty_input_creates_the_managed_blocks(linux, windows):
    for module, is_windows in ((linux, False), (windows, True)):
        assert violations(module, "", is_windows=is_windows) == []
        assert module.transform("").startswith(module.TOP_START + "\n")


def test_second_run_on_the_migrated_file_changes_nothing(linux):
    once = linux.transform(LEGACY_LINUX)
    assert linux.transform(once) == once
    # 管理の対象外の末尾に Codex が新しい表を足しても (これがいつもの形)、管理の部分は動かない
    grown = once + '\n[projects."/work/x"]\ntrust_level = "trusted"\n'
    assert linux.transform(grown) == grown


# --- 管理の対象外は触らない ---


def test_user_content_survives_including_tricky_toml(linux):
    user = (
        '#:schema https://developers.openai.com/codex/config-schema.json\n'
        '# 利用者のメモ (日本語)\n'
        'model = "gpt-6.1-sol"\n'
        'notify = ["python3", "-c", "print(1)"]\n'
        'instructions = """\n'
        "[shell_environment_policy]\n"
        "approval_policy = 'x'\n"
        "# chezmoi-managed:start\n"
        '"""\n'
        "\n"
        "[mcp_servers.docs]\n"
        'command = "npx"\n'
        "args = [\n"
        '  "-y",\n'
        '  "pkg@1",  # 版を固定\n'
        "]\n"
        'env = { KEY = "v", "A.B" = "[x]" }\n'
        "\n"
        "[[hooks.items]]\n"
        'name = "a"\n'
        "\n"
        "[[hooks.items]]\n"
        'name = "b"\n'
        "\n"
        "[features]\n"
        "multi_agent = true\n"
        "goals = false\n"
    )
    out = linux.transform(user)
    # マーカー・コメントの走査はしない (入力の複数行の文字列にマーカーと同じ行がある)
    assert violations(linux, user, is_windows=False, count_markers=False, check_comments=False) == []
    # 複数行の文字列の中の見出し・マーカー・キーは、設定ではない文字列として原文のまま残る
    assert tomllib.loads(out)["instructions"] == tomllib.loads(user)["instructions"]
    # 利用者のコメント・キーの並びは保たれ、[features] は廃止したキーだけが消える
    assert "# 利用者のメモ (日本語)" in out and "#:schema" in out
    assert tomllib.loads(out)["features"] == {"goals": False}
    assert tomllib.loads(out)["hooks"] == tomllib.loads(user)["hooks"]


def test_managed_keys_written_in_other_forms_are_replaced_not_duplicated(linux):
    # 管理するキーを、旧ブロックの外・点付き・インラインで書いても、値は 1 つになり TOML も壊れない
    text = (
        'approval_policy = "never"\n'
        'web_search = "cached"\n'
        'personality = "friendly"\n'
        'shell_environment_policy = { inherit = "all", set = { A = "1" } }\n'
        "analytics.enabled = true\n"
        "features.multi_agent = true\n"
        'windows.sandbox = "unelevated"\n'
    )
    assert violations(linux, text, is_windows=False) == []
    out = linux.transform(text)
    assert out.count("approval_policy") == 1 and out.count("web_search") == 1


def test_owned_table_subtrees_are_replaced_as_a_whole(linux):
    # shell_environment_policy 以下は木ごと管理するので、利用者が足した子の表 (set) も置き換わる
    text = '[shell_environment_policy]\ninherit = "all"\n\n[shell_environment_policy.set]\nFOO = "1"\n'
    assert "FOO" not in linux.transform(text)


def test_comments_next_to_removed_tables_are_kept(linux):
    # 取り除く表 (管理する表・空になる [features]) の直後・直上にある利用者のコメントは、消えない
    text = (
        "# 信頼する先 (最初の表の直上)\n"
        '[projects."/a"]\n'
        'trust_level = "trusted"\n'
        "\n"
        "[analytics]\n"
        "enabled = true\n"
        "\n"
        "# 次の表のメモ\n"
        "[tui]\n"
        "x = 1\n"
        "\n"
        "[features]\n"
        "multi_agent = true\n"
        "\n"
        "# 末尾のメモ\n"
    )
    out = linux.transform(text)
    assert violations(linux, text, is_windows=False) == []
    assert "# 信頼する先 (最初の表の直上)" in out and "# 次の表のメモ" in out and "# 末尾のメモ" in out
    # 直上のコメントは、その表と一緒に動く
    assert "# 次の表のメモ\n[tui]\n" in out
    assert '# 信頼する先 (最初の表の直上)\n[projects."/a"]\n' in out
    # 管理の対象外のコメントは増えも減りもしない
    assert linux.transform(out) == out


def test_unpaired_markers_are_dropped_without_eating_the_rest(linux):
    # 開始だけ・終了だけのマーカーが残っていても、その先の内容 (コメント・表) を巻き込まない
    for stray in ("# chezmoi-managed:start\n", "# chezmoi-managed:tables:end\n"):
        text = stray + "# 残すメモ\n" + 'model = "x"\n\n[tui]\nx = 1\n'
        out = linux.transform(text)
        # コメントの走査は組になったマーカーだけを前提にするので、ここでは明示の確認に替える
        assert violations(linux, text, is_windows=False, check_comments=False) == []
        assert "# 残すメモ" in out and tomllib.loads(out)["model"] == "x"
        assert linux.transform(out) == out


def test_features_written_as_a_multi_key_inline_table_is_left_alone(linux):
    # 2 キー以上のインラインテーブルの [features] からは multi_agent を除かない (対応しない。壊さず、無害なので残す)
    text = "features = { multi_agent = true, goals = false }\n"
    out = linux.transform(text)
    assert tomllib.loads(out)["features"] == {"multi_agent": True, "goals": False}
    assert tomllib.loads(out)["approval_policy"] == "on-request"


def test_crlf_and_bom_inputs_are_read_and_written_with_lf(linux):
    text = "\ufeff" + LEGACY_LINUX.replace("\n", "\r\n")
    out = linux.transform(text)
    assert "\r" not in out and not out.startswith("\ufeff")
    assert out == linux.transform(LEGACY_LINUX)


# --- 全探索・乱択・変異 ---

PREAMBLE = (
    'approval_policy = "never"\n',
    'web_search = "cached"\n',
    'personality = "friendly"\n',
    'model = "gpt-6.1-sol"\n',
    'shell_environment_policy = { inherit = "all" }\n',
    "features.multi_agent = true\n",
    "# 単独のコメント\n",
)
TABLES = (
    "[features]\nmulti_agent = true\n",
    "[features]\nmulti_agent = true\ngoals = false\n",
    '[shell_environment_policy]\ninherit = "all"\n',
    '[shell_environment_policy.set]\nFOO = "1"\n',
    "[analytics]\nenabled = true\n",
    '[windows]\nsandbox = "unelevated"\n',
    '[projects."/x"]\ntrust_level = "trusted"\n',
    "[tui]\nflag = 1\n",
    '[mcp_servers.a]\ncommand = "x"\nargs = [\n  "a",\n  "b",\n]\n',
    '[[hooks.items]]\nname = "h"\n',
    "# chezmoi-managed:tables:start\n[tui.nested]\nk = 1\n# chezmoi-managed:tables:end\n",
    "# 直上のメモ\n[tui2]\nx = 1\n",
    "# 浮いたメモ\n\n",
)
TOP_BLOCK_LEGACY = '# chezmoi-managed:start\napproval_policy = "untrusted"\npersonality = "pragmatic"\n# chezmoi-managed:end\n'


def cases():
    """前置きの部分集合 (全探索) と、表の 3 個までの組 (全探索。固定の順と乱択の順)、さらに大きい組の乱択。"""
    rng = random.Random(20261220)
    for mask in range(1 << len(PREAMBLE)):
        yield "".join(p for i, p in enumerate(PREAMBLE) if mask >> i & 1)
    for size in range(4):
        for combo in itertools.combinations(TABLES, size):
            yield "".join(combo)
            shuffled = list(combo)
            rng.shuffle(shuffled)
            yield TOP_BLOCK_LEGACY + "\n" + "\n".join(shuffled)
    for _ in range(900):
        pre = rng.sample(PREAMBLE, rng.randint(0, len(PREAMBLE)))
        tabs = rng.sample(TABLES, rng.randint(0, len(TABLES)))
        yield "".join(pre) + "\n" + "\n".join(tabs)


def valid_cases():
    for text in cases():
        try:
            tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            continue  # 点付きのキーと [表] の重複など、TOML として成り立たない組はここで除く
        yield text


@pytest.mark.parametrize("os_name", ["linux", "windows"])
def test_properties_hold_for_every_small_input(os_name, linux, windows):
    module = windows if os_name == "windows" else linux
    checked = 0
    for index, text in enumerate(valid_cases()):
        # Windows との差は [windows] の 1 表だけなので、全探索は Linux で行い、Windows は間引く
        if os_name == "windows" and index % 8:
            continue
        found = violations(module, text, is_windows=os_name == "windows")
        assert found == [], f"{found}\n--- 入力 ---\n{text}"
        checked += 1
    # 探索が空虚でない (有効な入力が十分な数ある)
    assert checked > (1000 if os_name == "linux" else 100)


def module_error(module: ModuleType) -> type[Exception]:
    return module.ConfigError


# (定数, 壊した値, 検査側 (violations) が落とさなければならないか)
# 管理を減らす変異は、実装の出力前の検査 (ConfigError) が止めてもよい。
# 管理を増やす (過剰に削る) 変異は、実装の検査が同じ定数を共有して盲目なので、検査側だけが捕まえられる。
MUTATIONS = [
    ("RETIRED_TOP_KEYS", frozenset(), False),  # personality を消さない
    ("RETIRED_FEATURES", frozenset(), False),  # multi_agent を消さない
    ("OWNED_TABLE_ROOTS", frozenset({"analytics"}), False),  # shell_environment_policy を木ごと置き換えない
    ("MANAGED_TOP_KEYS", frozenset({"sandbox_mode"}), False),  # approval_policy を置き換えない
    ("OWNED_TABLE_ROOTS", frozenset({"shell_environment_policy", "analytics", "windows", "tui"}), True),  # [tui] まで消す
    ("RETIRED_TOP_KEYS", frozenset({"personality", "model"}), True),  # 利用者の model まで消す
]


@pytest.mark.parametrize("mutation", MUTATIONS, ids=lambda m: f"{m[0]}-{len(m[1])}-{m[2]}")
def test_the_property_check_fails_on_a_broken_implementation(mutation, tmp_path):
    broken = load("linux", tmp_path)
    name, value, by_check_only = mutation
    setattr(broken, name, value)
    caught = False
    for text in valid_cases():
        try:
            caught = bool(violations(broken, text, is_windows=False))
        except module_error(broken):
            if by_check_only:
                pytest.fail(f"{name}: 実装の検査が止めた (検査側だけが捕まえるはずの変異)")
            caught = True  # 実装が自分の検査で止まる (ConfigError) のも検出のうち
        if caught:
            break
    assert caught, f"{name} を壊しても検査が落ちない (空虚な検査)"


# --- 子プロセス (chezmoi が実際に動かす形) ---


def run_script(module: ModuleType, stdin: bytes, **env: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, str(module.SCRIPT_PATH)],
        input=stdin,
        capture_output=True,
        env={**os.environ, **env},
        check=False,
    )


def test_broken_toml_stops_with_a_message_and_writes_nothing(linux):
    result = run_script(linux, b'approval_policy = \n[oops\n')
    assert result.returncode == 1
    assert result.stdout == b""
    assert "TOML として読めません" in result.stderr.decode("utf-8")


def test_utf8_is_used_even_when_the_console_code_page_is_cp932(linux):
    # 日本語 Windows の標準入出力は cp932 が既定。入出力を UTF-8 に固定していることを、cp932 の環境で確かめる
    text = "# 利用者のメモ — 日本語\nmodel = \"x\"\n"
    result = run_script(linux, text.encode("utf-8"), PYTHONIOENCODING="cp932", PYTHONUTF8="0")
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    out = result.stdout.decode("utf-8")
    assert "# 利用者のメモ — 日本語" in out
    assert tomllib.loads(out)["model"] == "x"
