"""`home/dot_config/agents/agy_exec.py` (pi-subagents の `external-cli` から agy を読み取り専用で呼ぶ変換) と、その agent 定義の試験。

守ることは次の 4 つ。agy 本体は呼ばず (モデルを呼ぶと課金・会話履歴が残る)、agy の出力を真似た代役の子プロセスで確かめる。

1. 標準入力のプロンプトが、agy の stream-json 入力 1 行として渡り、最終回答 (`result.response`) だけが標準出力へ出る (日本語を含む)。
2. 呼び出しに、書き込み・コマンド・MCP・URL の deny が付き、権限を緩める引数 (`--dangerously-skip-permissions` など) は通らない。
3. 失敗 (終了コード非 0・result が無い・status が SUCCESS でない・回答が空) は、黙って成功にせず非ゼロで止まる。
4. 作業ディレクトリが `$HOME` かその親のときは呼ばず、agy の探し方が作業ツリーの偽物を拾わない。
5. agent 定義 (`agy-exec.md.tmpl`) が、実在する変換スクリプトを、Windows の `\\` や `'` を含む homeDir でも壊れずに指す
   (実機の chezmoi で描画し、YAML として読んで確かめる)。
see docs/spec/cli-management.md#agy-を-pi-subagents-から呼ぶ
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "home/dot_config/agents/agy_exec.py"
AGY_MODEL = "gemini-4-neon-high"  # agent 定義で固定するモデル (agy models の ID)
AGENT_TEMPLATE = ROOT / "home/dot_pi/agent/agents/agy-exec.md.tmpl"

# agy の代役。標準入力の 1 行を検査して記録し、環境変数でなく引数の先頭 (モード) で出力を変える (子プロセスにするため、状態は引数だけ)。
FAKE_AGY = r'''
import json, sys

mode = sys.argv[1]
argv = sys.argv[2:]
line = sys.stdin.buffer.read().decode("ascii")  # 標準入力は ASCII だけ (日本語は \u エスケープ)
event = json.loads(line)
assert event["event"] == "user", event

def emit(**kw):
    sys.stdout.buffer.write((json.dumps(kw, ensure_ascii=False) + "\n").encode("utf-8"))

if mode == "echo":
    emit(event="init", init={"permission_mode": "request-review"})
    emit(event="step_update", step_update={"step_type": "tool", "state": "DONE"})
    emit(event="result", result={"status": "SUCCESS", "response": "受け取った: " + event["message"]["content"] + "\n\n", "error": None})
    sys.stderr.write("argv=" + json.dumps(argv) + "\n")
elif mode == "argv":
    emit(event="result", result={"status": "SUCCESS", "response": json.dumps(argv), "error": None})
elif mode == "noisy":
    sys.stdout.write("warning: not json\n{broken json\n")
    emit(event="result", result={"status": "SUCCESS", "response": "ok", "error": None})
elif mode == "error":
    emit(event="result", result={"status": "ERROR", "response": "", "error": "quota exceeded"})
elif mode == "empty":
    emit(event="result", result={"status": "SUCCESS", "response": "  ", "error": None})
    sys.stderr.write('jetski: no output produced — a tool required the "write_file" permission\n')
elif mode == "no-result":
    emit(event="init", init={})
elif mode == "exit3":
    emit(event="result", result={"status": "SUCCESS", "response": "ok", "error": None})
    sys.exit(3)
'''


@pytest.fixture(scope="module")
def agy_exec():
    spec = importlib.util.spec_from_file_location("agy_exec", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def fake_agy(tmp_path):
    path = tmp_path / "fake_agy.py"
    path.write_text(FAKE_AGY, encoding="utf-8")
    return path


def run_wrapper(fake: Path, mode: str, stdin: str, *args: str) -> subprocess.CompletedProcess[bytes]:
    """変換スクリプトを子プロセスで動かす。agy の代わりに fake を、モードを引数にして差し込む。"""
    driver = (
        "import importlib.util, sys\n"
        f"spec = importlib.util.spec_from_file_location('agy_exec', {str(SCRIPT)!r})\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        f"sys.exit(m.main(sys.argv[1:], agy=[sys.executable, {str(fake)!r}, {mode!r}]))\n"
    )
    return subprocess.run(
        [sys.executable, "-c", driver, *args], input=stdin.encode("utf-8"), capture_output=True, check=False
    )


# --- 1. 入力と出力 -----------------------------------------------------------------------------------------------


def test_the_prompt_reaches_agy_as_one_stream_json_line_and_only_the_response_comes_back(fake_agy):
    prompt = "日本語と\"引用\"と改行\nを含む\U0001f600"
    done = run_wrapper(fake_agy, "echo", prompt)

    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    assert done.stdout.decode("utf-8") == "受け取った: " + prompt + "\n"  # 末尾の空白は 1 つの改行にそろえる
    # init・step_update のイベントや stderr の診断は、標準出力に混ざらない (上の完全一致が見ている)
    assert b"permission_mode" not in done.stdout
    assert b"argv=" in done.stderr


def test_non_json_lines_in_the_stream_are_skipped(fake_agy):
    done = run_wrapper(fake_agy, "noisy", "hello")
    assert done.returncode == 0
    assert done.stdout == b"ok\n"


# --- 2. 権限 -----------------------------------------------------------------------------------------------------


def test_the_command_denies_writes_commands_mcp_and_urls_and_never_skips_permissions(agy_exec):
    command = agy_exec.build_command(["agy"], None, None)

    assert command[0] == "agy"
    assert command[1:7] == ["--input-format", "stream-json", "--output-format", "stream-json", "--no-server", "--settings"]
    settings = json.loads(command[7])
    assert settings["agentMode"] == ""
    assert set(settings["permissions"]["deny"]) == {
        "write_file(*)",
        "command(*)",
        "mcp(*)",
        "read_url(*)",
        "execute_url(*)",
    }
    assert "allow" not in settings["permissions"]  # 許可を足さない (許可の無い操作は非対話では自動拒否される)
    assert "--dangerously-skip-permissions" not in command
    assert "--mode" not in command
    assert len(command) == 8


def test_model_and_effort_are_passed_through(fake_agy):
    done = run_wrapper(fake_agy, "argv", "hi", "--model", "gemini-4-carbon-low", "--effort", "high")
    assert done.returncode == 0
    argv = json.loads(done.stdout)
    assert argv[argv.index("--model") + 1] == "gemini-4-carbon-low"
    assert argv[argv.index("--effort") + 1] == "high"
    assert "--settings" in argv


@pytest.mark.parametrize("flag", ["--dangerously-skip-permissions", "--mode=auto", "--settings", "--add-dir"])
def test_permission_related_arguments_are_rejected(fake_agy, flag):
    done = run_wrapper(fake_agy, "argv", "hi", flag)
    assert done.returncode == 2
    assert done.stdout == b""


# --- 3. 失敗 -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("error", "quota exceeded"),
        ("empty", "write_file"),  # 回答が空で終了コード 0 (許可の無い操作の自動拒否) でも、成功にしない。agy の stderr を残す
        ("no-result", "result イベントが無い"),
        ("exit3", "終了コード 3"),
    ],
)
def test_failures_are_not_reported_as_success(fake_agy, mode, message):
    done = run_wrapper(fake_agy, mode, "hi")
    assert done.returncode == 1
    assert message in done.stderr.decode("utf-8", "replace")
    assert done.stdout == b""


def test_empty_prompt_stops_with_a_usage_error(fake_agy):
    assert run_wrapper(fake_agy, "echo", "  \n").returncode == 2


def test_main_stops_with_a_usage_error_when_agy_is_not_found(agy_exec, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"hello")))
    monkeypatch.setattr(agy_exec, "find_agy", lambda: None)

    assert agy_exec.main([]) == 2
    assert "agy が見つからない" in capsys.readouterr().err


# --- 4. 作業ディレクトリと agy の探し方 -------------------------------------------------------------------------


def test_cwd_at_home_or_above_is_refused_and_below_is_allowed(agy_exec, tmp_path):
    home = tmp_path / "home" / "user"
    (home / "proj").mkdir(parents=True)
    (tmp_path / "other").mkdir()

    assert agy_exec.unsafe_cwd(home, home)
    assert agy_exec.unsafe_cwd(home.parent, home)  # 親 (ホームを含む)
    assert agy_exec.unsafe_cwd(Path(home.anchor), home)  # ルート
    assert not agy_exec.unsafe_cwd(home / "proj", home)
    assert not agy_exec.unsafe_cwd(tmp_path / "other", home)  # ホームの外の兄弟


def test_main_refuses_to_run_at_home(tmp_path):
    """`$HOME` で呼ぶと、agy を起動せずに終了コード 2。fake が記録を残すので、起動していないことも見る。"""
    marker = tmp_path / "agy-was-started"
    marker_agy = tmp_path / "marker_agy.py"
    marker_agy.write_text(f"import pathlib; pathlib.Path({str(marker)!r}).write_text('x')\n", encoding="utf-8")
    driver = (
        "import importlib.util, sys\n"
        f"spec = importlib.util.spec_from_file_location('agy_exec', {str(SCRIPT)!r})\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        f"sys.exit(m.main([], agy=[sys.executable, {str(marker_agy)!r}]))\n"
    )
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    done = subprocess.run(
        [sys.executable, "-c", driver], input=b"hi", capture_output=True, check=False, cwd=tmp_path, env=env
    )

    assert done.returncode == 2
    assert "$HOME" in done.stderr.decode("utf-8", "replace")
    assert not marker.exists()


def test_agy_is_looked_up_at_the_installer_location_first_and_never_inside_the_cwd(agy_exec, tmp_path, monkeypatch):
    home = tmp_path / "home"
    work = tmp_path / "work"
    elsewhere = tmp_path / "elsewhere"
    for d in (home / ".local" / "bin", work, elsewhere):
        d.mkdir(parents=True)
    installed = home / ".local" / "bin" / "agy"
    fake_in_cwd = work / "agy"
    on_path = elsewhere / "agy"
    for f in (installed, fake_in_cwd, on_path):
        f.write_text("x", encoding="utf-8")
    monkeypatch.setattr(agy_exec.Path, "home", classmethod(lambda cls: home))
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.chdir(work)

    # 既定の置き場所が先。PATH に偽物があっても使わない
    monkeypatch.setattr(agy_exec.shutil, "which", lambda _: str(fake_in_cwd))
    assert agy_exec.find_agy() == [str(installed)]

    installed.unlink()
    # 既定の置き場所に無く、PATH の結果が作業ツリーの中なら捨てる
    assert agy_exec.find_agy() is None
    # 作業ツリーの外なら使う
    monkeypatch.setattr(agy_exec.shutil, "which", lambda _: str(on_path))
    assert agy_exec.find_agy() == [str(on_path)]


# --- 5. agent 定義と配る範囲 -------------------------------------------------------------------------------------


def render_agent(home: str) -> str:
    """実機の chezmoi で、homeDir を差し込んで描画する (テンプレートの式を試験側で真似ない)。"""
    chezmoi = shutil.which("chezmoi")
    if chezmoi is None:
        pytest.skip("chezmoi is not installed")
    context = {"chezmoi": {"homeDir": home}}
    wrapped = "{{ with " + json.dumps(json.dumps(context)) + " | fromJson }}" + AGENT_TEMPLATE.read_text(encoding="utf-8") + "{{ end }}"
    done = subprocess.run(
        [chezmoi, "--source", str(ROOT), "execute-template"],
        input=wrapped,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def load_frontmatter(text: str) -> tuple[dict, str]:
    assert text.startswith("---\n")
    end = text.index("\n---\n", 4)
    return yaml.safe_load(text[4:end]), text[end + 5 :]


@pytest.mark.parametrize(
    "home", ["/home/applejxd", "C:/Users/applejxd", r"C:\Users\applejxd", r"C:\Users\O'Brien", "/home/a b/c"]
)
def test_the_agent_points_at_the_deployed_script_with_a_literal_path(home):
    """描画を YAML として読み直し、args の要素が homeDir そのままのパスになることを見る。
    `\\` は単一引用符の中でエスケープされず、`'` はテンプレートが重ねる。"""
    meta, body = load_frontmatter(render_agent(home))

    assert meta["name"] == "agy-exec"
    runner = meta["runner"]
    assert runner["type"] == "external-cli"
    assert runner["promptDelivery"] == "stdin"
    assert "adapter" not in runner  # 既製のアダプタは agy に無い。汎用の command の形
    assert runner["command"] == "uv"
    assert runner["args"] == ["run", "--no-project", "--quiet", f"{home}/.config/agents/agy_exec.py", "--model", AGY_MODEL]
    assert meta["async"] is True  # 汎用の command は非同期だけ
    assert "read-only" in body.lower()


def test_the_agent_pins_the_model_and_the_script_passes_it_through(agy_exec):
    """モデルは agent 定義の args で固定する。ラインナップが変わったら `agy models` で ID を見て、ここ 1 行を直す。
    変換スクリプトは `--model` だけを受け付け (権限に関わる引数は拒否)、agy の `--model` へそのまま渡す。"""
    meta, _ = load_frontmatter(render_agent("/home/applejxd"))
    tail = meta["runner"]["args"][4:]
    assert tail == ["--model", AGY_MODEL]
    args = agy_exec.parse_args(tail)
    assert args.model == AGY_MODEL and args.effort is None
    command = agy_exec.build_command(["agy"], args.model, args.effort)
    assert command[command.index("--model") + 1] == AGY_MODEL


def test_the_script_the_agent_points_at_exists_in_the_source_tree():
    match = re.search(r"\}\}/(\.config/agents/agy_exec\.py)", AGENT_TEMPLATE.read_text(encoding="utf-8"))
    assert match
    assert ROOT / "home" / match.group(1).replace(".config/", "dot_config/", 1) == SCRIPT
    assert SCRIPT.is_file()
