"""pi の権限の方針 (stock) を、実際の判定エンジンに通して、(コマンド → 判定) の表と照合する。

- ``pi-permission-policy.json`` を、``@gotgenes/pi-permission-system`` の判定エンジンに直接入れて評価する
  (YOLO は切った状態。bash は複合コマンドの分解とラッパーの床を含む)。
- ``home/dot_cc-safety-net/`` の規則を、``cc-safety-net`` の ``explain`` に通す。
- 表は ``test/agents/pi_stock/permission_cases.json``。規則を変えたら、表に例を足して回す
  (規則の書き間違いと、誤判定 = 通常の作業を止める・危険な形を通す、を開発の段階で見つける)。

pi の package が入っていない環境 (CI など) では skip する。skip は通過ではない。
see docs/spec/agent-config-generation.md#permission-system-の設定
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "home" / ".chezmoitemplates" / "pi-permission-policy.json"
PROJECT_POLICY = ROOT / ".pi" / "extensions" / "pi-permission-system" / "config.json"
CSN_RULES = ROOT / "home" / "dot_cc-safety-net" / "rules"
CSN_POLICY_MODIFIER = CSN_RULES.parent / "modify_policy.json.py"
CSN_BRANCH_RULE = "git.branch-force-delete"
DRIVER = ROOT / "test" / "agents" / "pi_stock" / "permission_check.mjs"
CASES = json.loads((ROOT / "test" / "agents" / "pi_stock" / "permission_cases.json").read_text(encoding="utf-8"))


# T3 の MCP ツール (pi では mcp__t3-code__<名前>)。判定表の t3_mcp に無い新しいツールが ask になることも確かめる
T3_FUTURE_TOOL = "a_future_tool_not_in_the_table"
T3_TOOLS = [(t, "allow") for t in CASES["t3_mcp"]["allow"]] + [(t, "ask") for t in [*CASES["t3_mcp"]["ask"], T3_FUTURE_TOOL]]
# mcp.json に宣言されたサーバ (T3 は宣言されない。宣言されないサーバの名前は、最初の ``__`` で分けられる)
MCP_SERVERS = ["agentcore-websearch", "websearch", "xsearch", "webfetch"]

AGENT_DIR = Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / ".pi" / "agent")
NODE_MODULES = AGENT_DIR / "npm" / "node_modules"
PERMISSION_PKG = NODE_MODULES / "@gotgenes" / "pi-permission-system"
JITI = NODE_MODULES / "jiti"
CSN_CLI = NODE_MODULES / "cc-safety-net" / "dist" / "bin" / "cc-safety-net.js"


def _alias_root() -> Path | None:
    """pi 本体の install (``@earendil-works/*`` を含む node_modules)。版を問わず、新しい方を使う。"""
    for base in (AGENT_DIR / "install" / "releases", Path(os.environ.get("PI_MANAGED_INSTALL_ROOT", "")) / "releases"):
        found = sorted(base.glob("*/node_modules/@earendil-works/pi-coding-agent")) if base.is_dir() else []
        if found:
            return found[-1].parents[1]
    return None


def _find_node() -> str | None:
    found = shutil.which("node")
    if found:
        return found
    if os.name == "nt":
        local_appdata = os.environ.get("LOCALAPPDATA")
        if local_appdata:
            shim = Path(local_appdata) / "mise" / "shims" / "node.exe"
            if shim.is_file():
                return str(shim)
    return None


NODE_BIN = _find_node()
ALIAS_ROOT = _alias_root()

needs_engine = pytest.mark.skipif(
    not (NODE_BIN and PERMISSION_PKG.is_dir() and JITI.is_dir()),
    reason="pi-permission-system の package か node が無い (pi を入れた機械でだけ回る)",
)
needs_csn = pytest.mark.skipif(
    not (NODE_BIN and CSN_CLI.is_file()),
    reason="cc-safety-net の package か node が無い (pi を入れた機械でだけ回る)",
)


def _home(value: str, *, flavor: str | None = None) -> str:
    """表の ``$HOME`` を、この機械のホームへ展開する (規則の ``~`` は規則の側だけが展開され、値は展開されない)。"""
    use_win = (flavor == "win32") or (flavor is None and os.name == "nt")
    home_str = str(Path.home()) if use_win else Path.home().as_posix()
    return value.replace("$HOME", home_str)


def run_engine(
    tmp_path: Path,
    *,
    flavor: str | None = None,
    bash=(),
    bash_cwd=None,
    surface=(),
    access=(),
    alias=(),
    mcp_tools=(),
    project=None,
    global_local=None,
    project_local=None,
    agents=None,
    agent_bash=(),
    name="in",
) -> dict:
    payload = {
        "pkg": str(PERMISSION_PKG),
        "jiti": str(JITI),
        "aliasRoot": str(ALIAS_ROOT) if ALIAS_ROOT else None,
        "flavor": flavor,
        "policy": json.loads(POLICY.read_text(encoding="utf-8")),
        "bash": list(bash),
        "bashCwd": bash_cwd,
        "surface": [[s[0], _home(s[1], flavor=flavor)] for s in surface],
        "access": [_home(c, flavor=flavor) for c in access],
        "alias": [[a[0], [_home(v, flavor=flavor) for v in a[1]]] for a in alias],
        "mcpTools": list(mcp_tools),
        "mcpServers": MCP_SERVERS,
    }
    if project is not None:
        payload["project"] = project
    if global_local is not None:
        payload["globalLocal"] = global_local
    if project_local is not None:
        payload["projectLocal"] = project_local
    if agents:
        payload["agents"] = agents
        payload["agentBash"] = [list(c) for c in agent_bash]
    src = tmp_path / f"{name}.json"
    src.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    done = subprocess.run(
        [NODE_BIN, str(DRIVER), str(src)], capture_output=True, text=True, encoding="utf-8", timeout=180, check=False
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


# 相対引数の絶対表記に TMPDIR や mkdtemp の語（例: -m）が混ざると、別の規則が勝つ。
BASH_FIXTURE_CWD = "C:/perm_project_fixture" if os.name == "nt" else "/perm_project_fixture"


@needs_engine
def test_permission_engine_matches_the_decision_tables(tmp_path):
    # 同じ入力・レスポンスの検査を一つの pytest 項目にし、worksteal でもエンジンを一度だけ起動する。
    result = run_engine(
        tmp_path,
        bash=[*[c["cmd"] for c in CASES["bash"]], *(cmd for cmd, _ in _tachy_apply_scope_cases())],
        bash_cwd=BASH_FIXTURE_CWD,
        surface=CASES["surface"],
        access=[c[0] for c in CASES["access"]],
        alias=CASES.get("alias", []),
        mcp_tools=[f"mcp__t3-code__{tool}" for tool, _ in T3_TOOLS],
    )
    failures = []
    for name, fn in (
        ("_check_bash_decisions", lambda: _check_bash_decisions(result)),
        ("_check_bash_rule_coverage", lambda: _check_bash_rule_coverage(result, tmp_path)),
        ("_check_surface_decisions", lambda: _check_surface_decisions(result)),
        ("_check_alias_decisions", lambda: _check_alias_decisions(result)),
        ("_check_t3_mcp_decisions", lambda: _check_t3_mcp_decisions(result)),
        ("_check_bash_path_effects", lambda: _check_bash_path_effects(result)),
    ):
        try:
            fn()
        except (AssertionError, KeyError, ValueError) as exc:
            # 判定のずれだけでなく、応答のキー欠落や表との件数ずれもまとめて示す。
            failures.append(f"{name} ({type(exc).__name__}): {exc}")
    assert not failures, "\n".join(failures)


def _check_bash_decisions(engine_result):
    """表の (コマンド → 判定)。ずれは、規則の書き間違い・通常の作業を止める誤判定・危険な形の見逃しのどれか。"""
    bad = []
    scope = [{"cmd": cmd, "perm": expected} for cmd, expected in _tachy_apply_scope_cases()]
    for case, got in zip([*CASES["bash"], *scope], engine_result["bash"], strict=True):
        if got["state"] != case["perm"]:
            bad.append(f"{case['cmd']!r}: 期待 {case['perm']} / 実際 {got['state']} ({got['pattern']})")
    assert not bad, "\n".join(bad)


def _check_bash_rule_coverage(engine_result, tmp_path):
    """方針の bash の規則は、表のどれかの例が当たる (当たらない規則は、書き間違いか、表の不足)。"""
    policy_rules = set(json.loads(POLICY.read_text(encoding="utf-8"))["permission"]["bash"]) - {"*"}
    hit = {g["pattern"] for g in engine_result["bash"][:len(CASES["bash"])]}
    assert not (policy_rules - hit), f"表のどの例も当たらない規則: {sorted(policy_rules - hit)}"

    # cwd に -m があると到達規則は変わるが、判定は deny のまま（表の固定 cwd は到達検査のため）。
    command = "python3 ./tachy_cli.py init --apply"
    index = next(i for i, case in enumerate(CASES["bash"]) if case["cmd"] == command)
    fixed = engine_result["bash"][index]
    (with_suffix,) = run_engine(tmp_path, bash=[command], bash_cwd=f"{BASH_FIXTURE_CWD}-m")["bash"]
    assert fixed["state"] == with_suffix["state"] == "deny", (fixed, with_suffix)
    assert fixed["pattern"] != with_suffix["pattern"], (fixed, with_suffix)


def test_docker_command_effects_stays_narrow_to_exec_and_guards_env_file():
    """docker の commandEffects は、ホストのマウントを伴わない exec 系だけに限り、唯一のホスト読取旗 --env-file を除外する。

    run / create / cp / build / compose はホストのパスを直接扱うため effects: [] にしない (fail-closed)。
    """
    docker = json.loads(POLICY.read_text(encoding="utf-8"))["commandEffects"]["docker"]
    assert "effects" not in docker, "docker 全体への effects 宣言はホストパスを扱うサブコマンドまで無検証化する"
    subs = docker["subcommands"]
    for forbidden in ("run", "create", "cp", "build", "compose", "save", "load"):
        assert forbidden not in subs, f"docker {forbidden} はホストファイルを扱うため inert にしない"
    container_subs = subs["container"]["subcommands"]
    for forbidden in ("run", "create", "cp"):
        assert forbidden not in container_subs, f"docker container {forbidden} は inert にしない"
    for target in (subs["exec"], container_subs["exec"]):
        assert target["effects"] == []
        assert "--env-file" in target["unlessOption"]


def test_external_directory_read_keeps_denies_and_asks_after_every_allow():
    """同じ面では最後に一致した規則が勝ち、値は symlink の実体・``..`` を含む綴りのどれかに一致すればよい。

    ``external_directory_read`` は、``*/../*``・``*/..`` より後ろに allow を一切置かない（後ろの allow が
    ``..`` や末尾 deny/ask を上書きするのを防ぐ）。
    唯一の例外として ``*/../*`` より前に ``~/.pi/agent/sessions`` / ``sessions/*`` の deny を置き、
    その直後（かつ ``*/../*`` より前）に ``subagent-artifacts`` 出力 2 パターンの allow を置くことで、
    生セッション読取の deny と subagent 出力の allow・``..`` 脱出の ask を両立する。
    ``external_directory`` (読み書き) も同じく、先頭の既定 ``*`` の後に allow、その後に ``*/../*``・``*/..`` と末尾の根 ask を並べる。
    """
    policy = json.loads(POLICY.read_text(encoding="utf-8"))["permission"]
    rules = policy["external_directory_read"]
    keys = list(rules)
    actions = [(v["action"] if isinstance(v, dict) else v) for v in rules.values()]
    dotdot_idx = keys.index("*/../*")
    assert keys[dotdot_idx : dotdot_idx + 2] == ["*/../*", "*/.."], "`..` の ask は連続して並べる"
    assert all(a != "allow" for a in actions[dotdot_idx:]), "`..` の ask より後ろに allow がある"
    # `..` より前の非 allow は ~/.pi/agent/sessions と ~/.pi/agent/sessions/* の deny だけ
    sessions_denies = {"~/.pi/agent/sessions", "~/.pi/agent/sessions/*"}
    pre_non_allow = {k for k, a in zip(keys[:dotdot_idx], actions[:dotdot_idx], strict=True) if a != "allow"}
    assert pre_non_allow == sessions_denies, f"`..` より前に予期しない非 allow がある: {sorted(pre_non_allow)}"
    for k in sessions_denies:
        assert actions[keys.index(k)] == "deny", k
    # subagent 出力の 2 パターンは sessions deny より後ろ、かつ `..` の ask より前
    for sub_allow in (
        "~/.pi/agent/sessions/*/subagent-artifacts/*_output.md",
        "~/.pi/agent/sessions/*/subagent-artifacts/outputs/*",
    ):
        idx = keys.index(sub_allow)
        assert actions[idx] == "allow"
        assert idx > max(keys.index(k) for k in sessions_denies), f"{sub_allow} が sessions deny より前にある"
        assert idx < dotdot_idx, f"{sub_allow} が `..` の ask より後ろにある"
    # extensions/*/logs は extensions/* の allow より後ろで deny
    for logs in ("~/.pi/agent/extensions/*/logs", "~/.pi/agent/extensions/*/logs/*"):
        idx = keys.index(logs)
        assert actions[idx] == "deny" and idx > dotdot_idx, logs
    bare = policy["external_directory"]
    bare_keys = list(bare)
    bare_actions = [(v["action"] if isinstance(v, dict) else v) for v in bare.values()]
    assert bare_keys[0] == "*" and bare_actions[0] == "ask", "external_directory の先頭は既定の ask にする"
    bare_after_default = bare_actions[1:]
    bare_first_non_allow = next(i for i, a in enumerate(bare_after_default) if a != "allow") + 1
    assert all(a != "allow" for a in bare_actions[bare_first_non_allow:]), "external_directory で allow が ask・deny の後ろにある"
    assert bare_keys[bare_first_non_allow : bare_first_non_allow + 2] == ["*/../*", "*/.."], (
        "external_directory でも `..` の ask は allow の直後に置く"
    )
    assert bare["*/../*"] == "ask" and bare["*/.."] == "ask"
    assert bare["~/AppData/Local/Temp"] == "ask", "Temp 根の末尾セパレータ形 (Temp/) を塞ぐため、allow より後ろに根 ask を置く"
    assert rules["~/AppData/Local/Temp"] == "ask" and rules["~/AppData/Local/mise/installs"] == "ask"


def test_deny_reasons_for_uv_and_mise_guide_venv_users_to_the_directory_form():
    """``venv/bin/python`` は uv・mise の実体への symlink で、判定は解決後の実体 (``~/.local/share/{uv,mise}/*`` の deny) に当たる。

    拒否の理由はエージェントへそのまま返るので、作業ツリーの venv は ``--python <venv のディレクトリ>`` で指定する
    案内を、4 規則の理由に持たせる (deny そのものは弱めない)。``VIRTUAL_ENV`` の環境変数は path ゲートが見ないため、案内しない。
    """
    path_write = json.loads(POLICY.read_text(encoding="utf-8"))["permission"]["path_write"]
    for root in ("~/.local/share/uv", "~/.local/share/mise"):
        for pattern in (root, f"{root}/*"):
            rule = path_write[pattern]
            assert isinstance(rule, dict) and rule["action"] == "deny", pattern
            assert "--python <venv のディレクトリ>" in rule["reason"], pattern


def _tachy_apply_scope_cases():
    """一般的な実行形と、同じ文言が引数データにある非実行形を交差させる。"""
    entries = (
        "tachy", "tachy.cmd", "/opt/bin/tachy", "./bin/tachy", "~/.local/bin/tachy",
        r"C:\\Tools\\tachy.cmd", '"/opt/tool bin/tachy"',
        "tachy_cli.py", "./tachy_cli.py", "python3 ./tachy_cli.py",
        "py -3 ./tachy_cli.py", "uv run --no-project python ./tachy_cli.py",
        '"tachy"', "'tachy'", r"\tachy", "python3 -m tachy", "py -3 -m tachy", "uv run python -m tachy",
    )
    for entry in entries:
        for separator in (" ", "\t"):
            for verb in ("init", '"init"', "'init'"):
                for flags in (("--apply",), ("--tier", "strict", "--apply")):
                    yield separator.join((entry, verb, *flags)), "deny"
            yield separator.join((entry, "--remote", "origin", "init", "--apply")), "deny"
            for args in (("init", "--emit-only"), ("doctor", "--json"), ("pr", "--dry-run")):
                yield separator.join((entry, *args)), "allow"
    for text in ("tachy init --apply", "/opt/bin/tachy init --apply", "python3 ./tachy_cli.py init --apply"):
        yield f'git commit -m "docs: {text}"', "allow"
        yield f'git commit --no-verify -m "docs: {text}"', "deny"
        yield f'rg -- "{text}" home', "allow"


def test_tachy_apply_rules_are_anchored_and_deny_statically():
    """実エンジンがない CI でも、判定表と人間専用操作の規則が欠落していないことを確認する。"""
    bash_rules = json.loads(POLICY.read_text(encoding="utf-8"))["permission"]["bash"]
    required = ("tachy*", '"tachy*', "'tachy*", r"\tachy*", "python*tachy_cli.py*", "bash*tachy*", "python*-m*tachy*")
    for prefix in required:
        assert bash_rules[f"{prefix}--apply*"]["action"] == "deny"
    assert all(not key.startswith("*") for key in bash_rules if "tachy" in key and "--apply" in key)


def test_repo_project_permission_config_denies_git_flow_finish_and_integrate():
    """この dotfiles リポジトリ限定のプロジェクト権限設定は git flow finish/integrate 系の deny を持ち、
    グローバルの bash ルールを上書きするワイルドカード（* など）を含まないことを静的に保証する。
    """
    cfg = json.loads(PROJECT_POLICY.read_text(encoding="utf-8"))
    assert set(cfg) <= {"$schema", "permission"}
    perm = cfg["permission"]
    assert "bash" in perm and "*" not in perm["bash"]
    expected_patterns = {
        "git flow integrate*",
        "git -C * flow integrate*",
        "git flow finish*",
        "git flow * finish*",
        "git -C * flow finish*",
        "git -C * flow * finish*",
        "git-flow integrate*",
        "git-flow finish*",
        "git-flow * finish*",
    }
    assert set(perm["bash"]) == expected_patterns
    for pat, rule in perm["bash"].items():
        assert isinstance(rule, dict) and rule.get("action") == "deny", pat
        assert "tachy" in rule.get("reason", ""), pat


def test_t3_mcp_allow_list_matches_the_policy():
    """T3 の MCP は、ツールごとに ``t3-code:<名前>`` で allow する (名前単位の規則。引数は区別できない。判定表と一致させる)。

    サーバ単位の ``t3-code`` の allow は、全ツールと将来の追加分まで通すので置かない。
    判定そのものは、``test_t3_mcp_decisions_match_the_table`` が確かめる。
    """
    mcp = json.loads(POLICY.read_text(encoding="utf-8"))["permission"]["mcp"]
    table = CASES["t3_mcp"]
    assert next(iter(mcp)) == "*" and mcp["*"] == "ask", "既定は ask。最後に一致した規則が勝つので、先頭に置く"
    assert "t3-code" not in mcp, "サーバ単位の allow は、全ツールと将来の追加分まで通す"
    t3 = {key.split(":", 1)[1]: value for key, value in mcp.items() if key.startswith("t3-code:")}
    assert set(t3.values()) == {"allow"}, "T3 のツールは、allow だけを足す (ask は既定、deny は理由つきで別に決める)"
    assert set(t3) == set(table["allow"]), "方針の allow と、判定表の allow が食い違っている"
    assert not set(table["allow"]) & set(table["ask"]), "判定表で、同じツールが allow と ask の両方にある"
    assert "t3-code:ci_rerun" not in mcp, "グローバル方針では ci_rerun を ask のまま維持する（dotfiles 限定 allow はプロジェクト設定）"


def test_repo_project_permission_config_only_allows_t3_ci_rerun():
    """この dotfiles リポジトリ限定のプロジェクト権限設定は mcp の t3-code:ci_rerun allow・
    t3-code:pull_request_create の理由付き deny と、bash の git flow finish/integrate 系 deny のみを含む。

    グローバルの mcp ルール（``*``: ask や pull_request_review 等）や
    グローバルの bash ルールを上書きするワイルドカードや他ツールの許可が入っていないことを、
    実エンジン不在環境でも静的に保証する。
    """
    cfg = json.loads(PROJECT_POLICY.read_text(encoding="utf-8"))
    assert set(cfg) <= {"$schema", "permission"}
    assert set(cfg["permission"]) == {"mcp", "bash"}
    mcp = cfg["permission"]["mcp"]
    assert set(mcp) == {"t3-code:ci_rerun", "t3-code:pull_request_create"}
    assert mcp["t3-code:ci_rerun"] == "allow"
    pr_create = mcp["t3-code:pull_request_create"]
    assert isinstance(pr_create, dict) and pr_create.get("action") == "deny"
    assert isinstance(pr_create.get("reason"), str) and "tachy pr" in pr_create["reason"]


# pi 組み込みの MCP の資源・スクリプトのツール (拡張の分類は ``mcp`` ではなく「その他の拡張ツール」)。(ツール名, 期待)
# 資源のツールは ``server`` などの引数に関わらず、名前だけで判定される (入力は対象の生成に使われない)。
PI_BUILTIN_MCP_TOOLS = [
    ("list_mcp_resources", "allow"),
    ("list_mcp_resource_templates", "allow"),
    ("read_mcp_resource", "ask"),
    ("codemode", "ask"),
]


@needs_engine
def test_builtin_mcp_resource_tools_are_classified_as_extension_tools(tmp_path):
    """資源ツール 3 本と ``codemode`` は、実ゲートの ``normalizeInput`` で、``mcp`` の面ではなくツール名の面になる。

    ``mcp`` の面になると、サーバ単位の allow (``websearch`` など) が、資源の本文を読むツールにも効いてしまう。
    拡張の更新で分類が変わったら、ここで落ちる。対照として、``mcp__websearch__web_search`` は ``mcp`` の面で allow。
    """
    names = [name for name, _ in PI_BUILTIN_MCP_TOOLS] + ["mcp__websearch__web_search"]
    result = run_engine(tmp_path, mcp_tools=names)["mcpTools"]
    bad = []
    for (name, want), got in zip(PI_BUILTIN_MCP_TOOLS, result, strict=False):
        if (got["surface"], got["values"], got["action"]) != (name, ["*"], want):
            bad.append(f"{name}: 期待 {name}/*/{want} / 実際 {got['surface']}/{got['values']}/{got['action']} ({got['pattern']})")
    assert not bad, "\n".join(bad)
    contrast = result[-1]
    assert contrast["surface"] == "mcp" and contrast["action"] == "allow", contrast


@needs_engine
def test_child_agents_keep_nohup_denied(tmp_path):
    """定義ファイルに bash がある子 (``bg_run`` は持たない) の実際の定義に、グローバルの方針を重ねて判定する。

    実効の道具は settings.json の ``agentOverrides`` が決め、実際に bash を持つのは worker だけ (scout・oracle は外される)。
    ここは定義ファイルを見るので、上書きが外れても方針が崩れないことまで固定する。

    読み取りだけではない ``nohup python x.py > run.log 2>&1 &`` の形が、YOLO を切った状態で deny のままであること。
    ラッパーの床 (``allow`` を ``ask`` に引き上げる) のため、子の frontmatter で allow に上書きしても ``ask`` にしかならない。
    YOLO が入った状態 (床の ``ask`` が自動承認される) と、他の形は固定しない。
    固定するのは方針の判定だけ。子が実際にバックグラウンドで投入できるかは、囲い (pib) の有無で変わり、ここでは固定しない
    (囲いの中では、コマンドの終了でバックグラウンドのジョブも消える。docs/spec/agent-config-generation.md の ``nohup`` の項)。
    """
    import re

    agents = {}
    for md in sorted((ROOT / "home" / "dot_pi" / "agent" / "agents").glob("*.md")):
        text = md.read_text(encoding="utf-8")
        tools = re.search(r"^tools:\s*(.*)$", text, re.M)
        if tools and "bash" in [x.strip() for x in tools.group(1).split(",")]:
            agents[md.stem] = text
    assert {"worker", "scout", "oracle"} <= set(agents), sorted(agents)
    cmd = "nohup python x.py > run.log 2>&1 &"
    result = run_engine(tmp_path, agents=agents, agent_bash=[(name, cmd) for name in agents])
    bad = [
        f"{name}: {cmd!r}: 期待 deny / 実際 {got['state']} ({got['pattern']})"
        for name, got in zip(agents, result["agentBash"], strict=True)
        if got["state"] != "deny"
    ]
    assert not bad, "\n".join(bad)


def _check_surface_decisions(engine_result):
    bad = []
    for case, got in zip(CASES["surface"], engine_result["surface"], strict=True):
        if got["action"] != case[2]:
            bad.append(f"{case[0]} {case[1]!r}: 期待 {case[2]} / 実際 {got['action']} ({got['pattern']})")
    assert not bad, "\n".join(bad)


@needs_engine
def test_sandbox_control_paths_are_denied_by_an_explicit_rule(tmp_path):
    """囲い・権限設定の制御ファイルは、**明示の規則**で ``path_write`` deny でなければならない。
    規則が無く既定の規則 (``*``) が答えたものは write・edit の path ゲートが素通りする (上流 describePathGate)。
    本物の判定エンジンで、配布する方針に対して確かめる (46.1.0 の config.local.json を含む)。"""
    paths = [
        "~/.local/bin/pi-sandbox-runner",
        "~/.local/bin/pib-shell",
        "~/.local/bin/pib",
        "~/.local/bin/pib-handoff",
        "~/.local/bin/khron",
        "~/.config/pi-sandbox/handoff.toml",
        "~/.config/pi-sandbox/runner.toml",
        "~/.config/pi-sandbox/runner.local.toml",
        "~/.pi/agent/settings.json",
        "~/.pi/agent/local-packages/pi-sandbox-toggle/src/index.ts",
        "~/.pi/agent/local-packages/pi-sandbox-toggle/src/policy.ts",
        "~/.pi/agent/local-packages/pi-sandbox-toggle/package.json",
        "~/.pi/agent/extensions/pi-permission-system/config.json",
        "~/.pi/agent/extensions/pi-permission-system/config.local.json",
        "~/repo/.git/config",
        "~/repo/.git/config.worktree",
        "~/repo/.git/worktrees/wt/config.worktree",
        "~/repo/.git/hooks",
        "~/repo/.git/hooks/pre-commit",
        "~/.bashrc",
        "~/.zshrc",
        "~/.zshenv",
        "~/.profile",
        "~/.config/shell",
        "~/.config/shell/shellrc.sh",
    ]
    surfaces = [("path_write", p.replace("~", "$HOME", 1)) for p in paths]
    surfaces.append(("path_read", "$HOME/.config/pi-sandbox/handoff.local.toml"))
    result = run_engine(tmp_path, surface=surfaces)
    bad = [
        f"{surface} {p}: {got['action']} ({got['pattern']})"
        for (surface, p), got in zip(surfaces, result["surface"], strict=True)
        if got["action"] != "deny" or got["pattern"] in (None, "*")
    ]
    assert not bad, "\n".join(bad)


def _check_alias_decisions(engine_result):
    """symlink の別名と解決後の実体を合わせた判定 (値のどれかに一致した、設定上で最後の規則が勝つ)。

    別名が allow に一致すれば、実体が既定の ask でも allow になる。実体側が、allow より後ろの ask に一致するときだけ ask に戻る。
    """
    bad = []
    for case, got in zip(CASES.get("alias", []), engine_result["alias"], strict=True):
        if got["action"] != case[2]:
            bad.append(f"{case[0]} {case[1]!r}: 期待 {case[2]} / 実際 {got['action']} ({got['pattern']})")
    assert not bad, "\n".join(bad)


def _check_t3_mcp_decisions(engine_result):
    """T3 の MCP ツールの判定。対象の生成は、手で書かず、実ゲートの ``normalizeInput`` をそのまま通す。

    allow は、意図した規則 (``t3-code:<名前>``) が当たって allow になる。ほかは既定の ask (``*``)。
    表に無い新しいツールも ask になる (サーバ単位の allow が入ると、ここで落ちる)。
    """
    bad = []
    for (tool, want), got in zip(T3_TOOLS, engine_result["mcpTools"], strict=True):
        pattern = f"t3-code:{tool}" if want == "allow" else "*"
        if (got["action"], got["pattern"]) != (want, pattern):
            bad.append(f"{tool}: 期待 {want} ({pattern}) / 実際 {got['action']} ({got['pattern']}) 対象 {got['values']}")
    assert not bad, "\n".join(bad)


def _check_bash_path_effects(engine_result):
    """bash のトークンの向き (read / write / unproven)。commandEffects の宣言と、それを外す旗が、意図どおりに効くこと。

    向きは surface の判定と合わせて読む: unproven は読み取りと書き込みの両方を調べ、厳しい方になる。
    """
    bad = []
    for case, got in zip(CASES["access"], engine_result["access"], strict=True):
        cmd, expected = case
        actual = [[_short(a["path"]), a["effect"]] for a in got]
        want = [[_norm_expected(e[0]), e[1]] for e in expected]
        if actual != want:
            bad.append(f"{cmd!r}: 期待 {want} / 実際 {actual}")
    assert not bad, "\n".join(bad)


_STATE_ORDER = {"allow": 0, "ask": 1, "deny": 2}


@needs_engine
def test_external_directory_fold_of_bash_access_matches_the_table(tmp_path):
    """bash のトークンの向きを external_directory の読取・書込の面へ当てた合成の判定 (T3 / Orca 添付の取り込み経路)。

    実ゲートと同じく、unproven は読取と書込の両方を調べて厳しい方を取り、read は読取だけ、write は書込だけを見る。
    添付 (``~/.t3/userdata/attachments/*``) は読取だけ allow なので、``cat 元 > .tmp/…`` (read) は通り、
    ``cp`` / ``mv`` / ``rm`` / ``ln`` / ``unzip`` / ``tar`` (unproven) と添付への書込は ask に止まる。
    ``external_directory`` (読み書き) に添付の allow を足すと、後者が全て素通りする (symlink の設置を含む) ので、
    この表が落ちるときは足した規則を見直す。``~/.t3`` 直下・兄弟・``..``・``~/.pi/agent``・chezmoi の元も従来のままにする。
    path 面や ``bash`` の規則は見ない (実ゲートの代用ではなく、規則と向きの合成の確認)。
    """
    table = CASES["access_fold"]
    cases = [(cmd, want) for want in ("allow", "ask", "deny") for cmd in table[want]]
    first = run_engine(tmp_path, access=[cmd for cmd, _ in cases], name="fold-access")
    probes: list[tuple[int, str, str]] = []
    for idx, accesses in enumerate(first["access"]):
        for acc in accesses:
            effect = acc["effect"]
            surfaces = {"read": ["read"], "write": ["write"]}.get(effect, ["read", "write"])
            probes.extend((idx, acc["path"], f"external_directory_{direction}") for direction in surfaces)
    second = run_engine(tmp_path, surface=[[surface, path] for _, path, surface in probes], name="fold-surface")
    # 添付を読む allow の例は、向きが 1 件以上出ること (綴りが認識されなくなって空虚に通る、を防ぐ)
    for idx, (cmd, want) in enumerate(cases):
        if want == "allow" and "attachments" in cmd:
            assert first["access"][idx], f"外部パスが 1 件も投影されない (空虚に allow になる): {cmd!r}"
    got = ["allow"] * len(cases)
    for (idx, _, _), result in zip(probes, second["surface"], strict=True):
        if _STATE_ORDER[result["action"]] > _STATE_ORDER[got[idx]]:
            got[idx] = result["action"]
    bad = [f"{cmd!r}: 期待 {want} / 実際 {state}" for (cmd, want), state in zip(cases, got, strict=True) if state != want]
    assert not bad, "\n".join(bad)


def test_t3_attachments_are_read_only_allowed_and_never_in_the_read_write_surface():
    """T3 / Orca 添付は ``external_directory_read`` だけで allow し、``external_directory`` (読み書き) には足さない。

    ``external_directory`` の規則は読取・書込の両方の面へ展開される。そこへ添付の allow を足すと、
    ``rm``・``mv``・``ln -s`` の宛先・リダイレクトなど書込を含む操作も添付の配下で確認なしに通る。
    許可領域内の symlink は実体より後ろの allow が勝つ (判定表の ``alias``) ため、添付配下に symlink を
    置ける状態は ``external_directory_read`` の境界の外を読む経路になり得る。
    """
    permission = json.loads(POLICY.read_text(encoding="utf-8"))["permission"]
    for pattern in ("~/.t3/userdata/attachments/*", "~/.orca/agent-session-attachments/*"):
        assert permission["external_directory_read"][pattern] == "allow", pattern
        assert pattern not in permission["external_directory"], pattern
        assert "external_directory_write" not in permission or pattern not in permission["external_directory_write"], pattern
    # 添付の根や ~/.t3 全体へ広げる規則は置かない
    for surface in ("external_directory", "external_directory_read"):
        for pattern, value in permission[surface].items():
            action = value["action"] if isinstance(value, dict) else value
            if action == "allow":
                assert not pattern.startswith("~/.t3") or pattern == "~/.t3/userdata/attachments/*", (surface, pattern)


def _norm_expected(path: str) -> str:
    return path.lower().replace("$home", "$HOME") if os.name == "nt" else path


def _short(path: str) -> str:
    """ホームを ``$HOME`` に戻して、表と同じ書き方にする (Windows の win32PathFlavor は小文字・バックスラッシュに畳み込む)。"""
    if os.name == "nt":
        norm = path.replace("\\", "/")
        home_low = Path.home().as_posix().lower()
        if norm.lower().startswith(home_low):
            rest = norm[len(home_low) :]
            return "$HOME" + rest.lower()
        return norm.lower()
    home = str(Path.home())
    return path.replace(home, "$HOME", 1) if path.startswith(home) else path


@needs_engine
def test_project_config_recipe(tmp_path):
    """docs の「プロジェクト単位でデータセットを読み取り専用にする」と 46.1.0 (#1122) の config.local.json スコープ優先順を確かめる。

    Linux CI の max-skipped 予算 (120) を膨らませないよう、1 つのテスト関数内でまとめて検証する。
    """
    for variant in ("project", "project_deny_write"):
        case = CASES[variant]
        got = run_engine(tmp_path, surface=case["surface"], project=case["config"], name=variant)
        bad = [
            f"{variant}: {s[0]} {s[1]!r}: 期待 {s[2]} / 実際 {g['action']} ({g['pattern']})"
            for s, g in zip(case["surface"], got["surface"], strict=True)
            if g["action"] != s[2]
        ]
        assert not bad, "\n".join(bad)

    pkg_json = json.loads((PERMISSION_PKG / "package.json").read_text(encoding="utf-8"))
    major = int(pkg_json["version"].split(".", 1)[0])
    if major >= 46:
        got = run_engine(
            tmp_path,
            surface=[
                ["external_directory_read", "/data/only-global-local/a.csv"],
                ["external_directory_read", "/data/override/a.csv"],
                ["external_directory_read", "/tmp/a.txt"],
            ],
            global_local={
                "permission": {
                    "external_directory_read": {
                        "/data/only-global-local/*": "allow",
                        "/data/override/*": "allow",
                    }
                }
            },
            project={"permission": {"external_directory_read": {"/data/override/*": "deny"}}},
            project_local={"permission": {"external_directory_read": {"/data/override/*": "allow"}}},
            name="local_scopes",
        )
        assert [g["action"] for g in got["surface"]] == ["allow", "allow", "allow"]

        # dotfiles リポジトリの実プロジェクト設定を重ねたとき、t3-code:ci_rerun のみが allow、
        # t3-code:pull_request_create が deny になり、グローバルの "*: ask" や他の t3-code:*（pull_request_review 等）は
        # そのまま維持されること、かつ git flow finish/integrate 系のみ deny になりグローバルの bash ルールは壊れないこと
        repo_project = json.loads(PROJECT_POLICY.read_text(encoding="utf-8"))
        bash_checks = [
            ("git status", "allow"),
            ("git push origin develop", "deny"),
            ("sudo ls", "deny"),
            ("gh pr create --title x", "ask"),
            ("git flow feature start foo", "allow"),
            ("git flow feature finish foo", "deny"),
            ("git flow finish", "deny"),
            ("git -C /x flow feature finish foo", "deny"),
            ("git -C /x flow finish", "deny"),
            ("git flow integrate develop", "deny"),
            ("git -C /x flow integrate develop", "deny"),
            ("git-flow feature finish foo", "deny"),
            ("git-flow finish", "deny"),
            ("git-flow integrate develop", "deny"),
            ("git flow feature publish foo", "deny"),
        ]
        proj_got = run_engine(
            tmp_path,
            bash=[cmd for cmd, _ in bash_checks],
            mcp_tools=[f"mcp__t3-code__{tool}" for tool, _ in T3_TOOLS]
            + ["mcp__unknown-server__dangerous_tool"],
            project=repo_project,
            name="repo_project_combined",
        )
        bad_bash = [
            f"project {cmd!r}: 期待 {want} / 実際 {got_b['state']} ({got_b['pattern']})"
            for (cmd, want), got_b in zip(bash_checks, proj_got["bash"], strict=True)
            if got_b["state"] != want
        ]
        assert not bad_bash, "\n".join(bad_bash)
        mcp_got = proj_got["mcpTools"]
        bad_mcp = []
        for (tool, global_want), got_tool in zip(T3_TOOLS, mcp_got[:-1], strict=True):
            if tool == "ci_rerun":
                want, pattern = "allow", "t3-code:ci_rerun"
            elif tool == "pull_request_create":
                want, pattern = "deny", "t3-code:pull_request_create"
            else:
                want = global_want
                pattern = f"t3-code:{tool}" if want == "allow" else "*"
            if (got_tool["action"], got_tool["pattern"]) != (want, pattern):
                bad_mcp.append(
                    f"project {tool}: 期待 {want} ({pattern}) / 実際 {got_tool['action']} ({got_tool['pattern']})"
                )
        unknown = mcp_got[-1]
        if (unknown["action"], unknown["pattern"]) != ("ask", "*"):
            bad_mcp.append(f"unknown MCP: 期待 ask (*) / 実際 {unknown['action']} ({unknown['pattern']})")
        assert not bad_mcp, "\n".join(bad_mcp)

    if os.name == "nt":
        # Windows 実機では win32PathFlavor におけるバックスラッシュ・大文字小文字違い・`..\` トラバーサル・`py -3 -X utf8` も検証する
        win_surface = [
            ["path_read", r"$HOME\AppData\Roaming\GitHub CLI\hosts.yml", "deny"],
            ["path_read", r"$HOME\APPDATA\ROAMING\GCLOUD\credentials.db", "deny"],
            ["path_read", r"$HOME\AppData\Roaming\Bitwarden CLI\data.json", "deny"],
            ["path_read", r"$HOME\AppData\Roaming\pip\pip.ini", "deny"],
            ["path_read", r"$HOME\_NETRC", "deny"],
            ["path_read", r"$HOME\.NPMRC", "deny"],
            ["path_write", r"$HOME\AppData\Local\mise\shims\uv.exe", "deny"],
            ["path_write", r"$HOME\AppData\Local\Programs\pi\current\pi.exe", "deny"],
            ["path_write", r"$HOME\AppData\Local\uv\python\cpython\python.exe", "deny"],
            ["path_write", r"$HOME\AppData\Roaming\uv\uv.toml", "deny"],
            ["external_directory_read", r"$HOME\.agents\skills\formal-verify\SKILL.md", "allow"],
            ["external_directory_read", r"$HOME\.config\agents\env_check.py", "allow"],
            ["external_directory_write", r"$HOME\.config\agents\env_check.py", "ask"],
        ]
        win_alias = [
            [
                "external_directory_read",
                [
                    r"$HOME\.pi\agent\pi-permissions.jsonc",
                    r"$HOME\.agents\skills\..\..\.pi\agent\pi-permissions.jsonc",
                ],
                "deny",
            ],
            [
                "external_directory_read",
                [r"$HOME\.agents\skills\..\other\file.txt"],
                "ask",
            ],
        ]
        res = run_engine(
            tmp_path,
            flavor="win32",
            surface=win_surface,
            alias=[[a[0], a[1]] for a in win_alias],
            access=["py -3 -X utf8 $HOME/.config/agents/env_check.py names"],
            name="win32_checks",
        )
        for case, got in zip(win_surface, res["surface"], strict=True):
            assert got["action"] == case[2], f"{case}: {got}"
        for case, got in zip(win_alias, res["alias"], strict=True):
            assert got["action"] == case[2], f"{case}: {got}"
        access_entries = res["access"][0]
        expected_env_check = str(Path.home() / ".config" / "agents" / "env_check.py").lower()
        assert [[a["path"], a["effect"]] for a in access_entries] == [[expected_env_check, "read"]], access_entries


def _explain(home: Path, workdir: Path, cmd: str) -> dict:
    env = {**os.environ, "CC_SAFETY_NET_HOME": str(home)}
    done = subprocess.run(
        [NODE_BIN, str(CSN_CLI), "explain", "--json", cmd],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        env=env,
        cwd=workdir,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-1000:]
    return json.loads(done.stdout)


def _render_csn_policy(raw: bytes) -> bytes:
    return subprocess.run(
        [sys.executable, str(CSN_POLICY_MODIFIER)],
        input=raw, capture_output=True, check=True, timeout=10,
    ).stdout


def test_cc_safety_net_policy_only_adds_the_hint():
    """関連する設定の有無を全探索し、既存の値と冪等性を検査する。"""
    for safety, overrides, other_message, own_message in product((False, True), repeat=4):
        original = {"version": 1}
        if safety:
            original["safety"] = {"level": "strict", "overrides": {"fail_closed": True}}
        protection = {}
        if overrides:
            protection["overrides"] = {"git.reset-hard": "on", CSN_BRANCH_RULE: "on"}
        messages = {}
        if other_message:
            messages["git.reset-hard"] = {"reason": "作業中の変更を確認してください。"}
        if own_message:
            messages[CSN_BRANCH_RULE] = {"reason": "利用者が設定した案内。"}
        if messages:
            protection["messages"] = messages
        if protection:
            original["destructive_command_protection"] = protection
        raw = json.dumps(original).encode("utf-8")
        rendered = _render_csn_policy(raw)
        assert _render_csn_policy(rendered) == rendered
        if own_message:
            assert rendered == raw
            continue
        actual = json.loads(rendered)
        actual_protection = actual["destructive_command_protection"]
        hint = actual_protection["messages"].pop(CSN_BRANCH_RULE)
        assert hint["intent"] == "use_alternative"
        assert "`tachy cleanup --worktrees --dry-run`" in hint["reason"]
        assert "`tachy cleanup --worktrees`" in hint["reason"]
        if not actual_protection["messages"]:
            del actual_protection["messages"]
        if not actual_protection:
            del actual["destructive_command_protection"]
        assert actual == original


@pytest.mark.parametrize("raw", [
    b"{", b"\xff", b"null", b"[]", b"{}", b'{"version":true}', b'{"version":2}',
    b'{"version":1,"destructive_command_protection":null}',
    b'{"version":1,"destructive_command_protection":{"messages":[]}}',
])
def test_cc_safety_net_policy_does_not_repair_invalid_input(raw):
    assert _render_csn_policy(raw) == raw


@needs_csn
def test_cc_safety_net_branch_force_delete_hint(tmp_path):
    home = tmp_path / "csn"
    home.mkdir()
    workdir = tmp_path / "work"
    workdir.mkdir()
    cmds = ["git branch -D ai/example", "git -C . branch --delete --force ai/example", "git branch -d ai/example"]
    expected = [("blocked", CSN_BRANCH_RULE), ("blocked", CSN_BRANCH_RULE), ("allowed", None)]
    before = [_explain(home, workdir, cmd) for cmd in cmds]
    policy = _render_csn_policy(b"")
    (home / "policy.json").write_bytes(policy)
    after = [_explain(home, workdir, cmd) for cmd in cmds]
    hint = json.loads(policy)["destructive_command_protection"]["messages"][CSN_BRANCH_RULE]["reason"]
    for old, new, (result, rule_id) in zip(before, after, expected, strict=True):
        assert old["configValid"] and new["configValid"]
        assert (old["result"], old.get("ruleId")) == (new["result"], new.get("ruleId")) == (result, rule_id)
        if result == "blocked":
            assert old["reason"] != hint and new["reason"] == hint


@needs_csn
def test_cc_safety_net_decisions_match_the_table(tmp_path):
    """cc-safety-net (リポジトリの規則つき) が、表の blocked / allowed と一致すること。"""
    home = tmp_path / "csn"
    shutil.copytree(CSN_RULES, home / "rules")
    workdir = tmp_path / "work"
    workdir.mkdir()
    cases = CASES["bash"]
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda c: _explain(home, workdir, c["cmd"]), cases))
    bad = [
        f"{c['cmd']!r}: 期待 {c['csn']} / 実際 {r['result']} ({r.get('ruleId', '')})"
        for c, r in zip(cases, results, strict=True)
        if r["result"] != c["csn"]
    ]
    assert not bad, "\n".join(bad)


def test_cc_safety_net_rulebook_files_are_wellformed():
    """配る規則ファイルの形 (cc-safety-net が無くても検査できる範囲)。"""
    rule = json.loads((CSN_RULES / "rule.json").read_text(encoding="utf-8"))
    assert rule["version"] == 1 and rule["rules"] == ["dotfiles-guard"]
    assert {"name": "bg_run", "cwd": "cwd"} in rule["command_tools"]  # bg_run の中身も解析させる
    book = json.loads((CSN_RULES / "dotfiles-guard" / "rulebook.json").read_text(encoding="utf-8"))
    assert book["name"] == "dotfiles-guard" and book["rulebook_version"] == 1
    assert [r["name"] for r in book["rules"]] == [
        "git-push",
        "git-commit-no-verify",
        "git-hooks-override",
    ]
    assert all(r["command"] in book["allowed_commands"] for r in book["rules"])
