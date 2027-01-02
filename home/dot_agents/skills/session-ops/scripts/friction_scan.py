"""pi のセッションログから、利用者の「不満・摩擦」およびモデル・subagent 相性の手がかりを集める。

出力は `.tmp/friction/<日付>/` の `report.md` と `report.json` だけ (リポジトリには置かない。ログには勤務先の情報や秘密が入り得る)。
決定的な指標 (ツールのエラー・拒否・二重承認・モデル別エラー率・モデル切替・subagent 起動結果など) と、利用者の発話の抜粋を出す。
抜粋の分類と改善提案は、`session-ops` の references/friction.md に従う。
使い方: python3 ~/.agents/skills/session-ops/scripts/friction_scan.py [--root ~/.pi/agent/sessions] [--since 2026-10-01]
      [--session latest|<ファイル>] [--out .tmp/friction]
      確認の結果 (承認・拒否・時間切れ) の表だけ: ... --approvals [--json]
      モデル別・subagent 役別の集計だけ:         ... --models [--json] [--settings ~/.pi/agent/settings.json]
see home/dot_agents/skills/session-ops/SKILL.md
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import measure_routing

# 利用者の発話に含まれる「不満・訂正・手間」の手がかり。偽陽性が多いので、分類は人か子エージェントが行う
CUES = re.compile(
    r"ちょっと待っ|待って|ごめん|違う|そうじゃ|ではなく|やばい|困る|困って|不満|面倒|手間|煩わし|多すぎ|増える|増えて|"
    r"なんで|どうして|やり直|戻して|減らし|避けた|避けて|意識して|ないよね|ないはず|でいい\?|大丈夫\?|心配|コスト"
)
PRIVATE_KEY_BEGIN_RE = re.compile(r"-----BEGIN ([A-Z ]{0,40}PRIVATE KEY(?: BLOCK)?)-----")
EMAIL_DOMAIN_RE = re.compile(r"@[\w-]{1,255}\.[\w.-]{1,255}")
SECRET_RES = (
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}\b"), "<token>"),
    (re.compile(r"\b(?:sk|pk|xox[abp])-[A-Za-z0-9-]{16,}\b"), "<token>"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<aws-key>"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "<api-key>"),
    (re.compile(r"\b([A-Za-z][A-Za-z0-9+.-]{0,15}://)[^\s/@:]+:[^\s/@]*@"), r"\1<redacted>@"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE), "Bearer <token>"),
    (re.compile(r"\bBasic\s+[A-Za-z0-9+/=]{16,}"), "Basic <token>"),
    (
        re.compile(
            r"((?:password|passwd|secret|token|api[_-]?key|apikey|private[_-]?key)[\w-]{0,32}[\"']?[ \t]*[=:][ \t]*)"
            r"(?:\"[^\"]*\"|'[^']*'|[^\s,;)}\]]+)",
            re.IGNORECASE,
        ),
        r"\1<redacted>",
    ),
)
EXCERPT_CHARS = 240
MAX_EXCERPTS = 80
MAX_MODEL_EXAMPLES = 25
MIN_PER_MODEL_TURNS = 20
MIN_PER_SUBAGENT_CALLS = 10
SMOOTH_MIN_TOOL_CALLS = 10
SMOOTH_MAX_ERRORS = 1
FRICTION_WINDOW_TURNS = 3

SETTINGS_FILE = "~/.pi/agent/settings.json"
SUBAGENT_SINGLE_NOTICE_RE = re.compile(
    r"^(?:Background task|Detached foreground task) (completed|failed|paused|stopped): \*\*([^*]+)\*\*",
    re.MULTILINE,
)
SUBAGENT_GROUPED_HEADER_RE = re.compile(
    r"^Background tasks completed \(\d+\): (.+)$",
    re.MULTILINE,
)
SUBAGENT_BOLD_AGENT_RE = re.compile(r"\*\*([^*]+)\*\*")
SUBAGENT_WORKFLOW_CHILD_RE = re.compile(
    r"^Workflow child (completed|failed|paused|stopped): \*\*([^*]+)\*\*",
    re.MULTILINE,
)
AUTOMATED_USER_PREFIXES = (
    "<pi_subagents_notice ",
    "[T3 Code: the agent in T3 thread ",
    "[T3 Code: this message came through T3 Code's tools, not from the user typing in this chat.]",
    "Background job finished:",
    "Background jobs from the same turn are still running",
    "Pull request #",
    "Update on pull request #",
)
# T3 Code の定期タスクの起動文と委譲タスクの通知。人が一部を引用したり書き換えたりした訂正を落とさないよう、
# 定型の見出し (質問待ちの通知は 1 行の定型文の全体) まで一致することを求める。
# 自由な文を通すのは件名だけで、機械が作る ID は空白や日本語を含まない文字に限る
_T3_ID = r"[A-Za-z0-9%:._~/-]+"
_T3_SCHEDULED = (
    r'\[T3 Code: scheduled task "' + _T3_ID + r'" sent this prompt, not the user typing in this chat\.\]'
)
_T3_QUOTED_NOTICE = (
    r'Delegated task "[^\n]*?" \[[a-z_]+\] (?:in child thread thread:' + _T3_ID + r" )?"
    r"\(…[A-Za-z0-9._~-]{1,16}\):"
)
_T3_NODE_HEADER = (
    r"\([^\n]*?\) (?:in child thread thread:" + _T3_ID + r" )?\[[a-z_]+\](?::|\n|$)"
)
_T3_JSON_PAIR = r'"[A-Za-z]+":"' + _T3_ID + '"'
_T3_BLOCKED = (
    r"is blocked on a question(?:"
    r"\. Use t3_pending_request with \{" + _T3_JSON_PAIR + "(?:," + _T3_JSON_PAIR + r")*\} for both actions\. "
    r"Read it with action read\. If still pending, answer with action respond when the answer follows from "
    r"the task or the user's instructions\. Otherwise ask the user first\."
    r"| and cannot continue until it is answered\. Read it with t3_pending_request action read, "
    r"threadId " + _T3_ID + ", and requestId " + _T3_ID + r"\. Answer it with action respond when the answer "
    r"follows from the task or the user's instructions; otherwise ask the user, then answer it\. "
    r"If it is no longer pending, it was answered or dismissed\.)"
)
T3_NOTICE_RE = re.compile(
    _T3_SCHEDULED
    + "|" + _T3_QUOTED_NOTICE
    + "|Delegated task node:delegated-task:" + _T3_ID + " (?:" + _T3_NODE_HEADER + "|" + _T3_BLOCKED + ")"
)
# pi-subagents が子セッションへ渡す依頼文。子の最初の発話が起動依頼。後続の発話は人の訂正を残すため、
# pi-subagents が自動で送る定型 (再開の見出し・fork の前置き・中断からの復帰) と一致するときだけ除く
SUBAGENT_TASK_PREFIX = "Task: "
SUBAGENT_FOLLOWUP_PREFIXES = (
    "Task: You are a delegated subagent running from a fork of the parent session. "
    "Treat the inherited conversation as reference-only context, not a live thread to continue. "
    "Do not continue or answer prior messages as if they are waiting for a reply. "
    "Your sole job is to execute the task below and return a focused result for that task using your tools."
    "\n\nTask:\n",
    "Task: The prior run ended from a provider/transport abort after useful progress. "
    "Continue from the current files and transcript. Do not restart. "
    "Fix any validation failure or write the required report. Finish with final output.",
)
SUBAGENT_REVIVE_RE = re.compile(
    r"Task: You are reviving a previous subagent conversation\.\n\n"
    r"Original run: [A-Za-z0-9._-]+\nOriginal agent: "
)


def _redact_private_keys(text: str) -> str:
    out: list[str] = []
    pos = 0
    while True:
        match = PRIVATE_KEY_BEGIN_RE.search(text, pos)
        if not match:
            out.append(text[pos:])
            break
        out.append(text[pos : match.start()])
        out.append("<private-key>")
        end = text.find(f"-----END {match.group(1)}-----", match.end())
        if end < 0:
            break
        eol = text.find("\n", end)
        pos = len(text) if eol < 0 else eol
    return "".join(out)


def _is_email_local_char(char: str) -> bool:
    return char.isalnum() or char in "_.+-"


def _redact_emails(text: str) -> str:
    """`@` を起点に局所部を逆走査することで、`@` の無い巨大行でも O(n) で処理する。"""
    at = text.find("@")
    if at < 0:
        return text
    out: list[str] = []
    last = 0
    while at >= 0:
        domain = EMAIL_DOMAIN_RE.match(text, at)
        if domain:
            start = at
            while start > last and (at - start) < 128 and _is_email_local_char(text[start - 1]):
                start -= 1
            if start < at:
                out.append(text[last:start])
                out.append("<email>")
                last = domain.end()
                at = text.find("@", last)
                continue
        at = text.find("@", at + 1)
    out.append(text[last:])
    return "".join(out)


def redact(text: str) -> str:
    text = _redact_private_keys(text)
    for pattern, repl in SECRET_RES:
        text = pattern.sub(repl, text)
    return _redact_emails(text)


def _one_line_excerpt(text: str, limit: int = EXCERPT_CHARS) -> str:
    # 巨大文字列での負荷を抑えつつ、トークン途中切断を防ぐため十分な頭部分(4096文字)に redact を掛けてから切る
    cleaned = re.sub(r"\s+", " ", redact(text[:4096])).strip()
    return cleaned[:limit]


def _read_jsonl_lines(path: Path) -> list[str]:
    """U+2028 / U+2029 で JSONL 行を誤分割しないよう `\\n` のみで分割する。"""
    try:
        return path.read_text(encoding="utf-8", errors="replace").split("\n")
    except OSError:
        return []


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            str(c.get("text", ""))
            for c in content
            if isinstance(c, dict) and c.get("type") == "text"
        )
    return ""


def calls_of(message: dict) -> list[dict]:
    content = message.get("content")
    if not isinstance(content, list):
        return []
    return [c for c in content if isinstance(c, dict) and c.get("type") in ("toolCall", "tool_use")]


def call_args(call: dict) -> dict:
    args = call.get("arguments")
    if not isinstance(args, dict):
        args = call.get("input")
    return args if isinstance(args, dict) else {}


def error_head(text: str) -> str:
    stripped = text.lstrip()
    if not stripped:
        return ""
    nl = stripped.find("\n")
    first_raw = stripped[:2000] if nl < 0 else stripped[: min(nl, 2000)]
    first = redact(first_raw.rstrip("\r"))
    first = re.sub(r"\d+", "N", first)
    return first[:100]


def is_automated_user_text(text: str, *, is_child: bool = False, first: bool = False) -> bool:
    """`first` は、そのセッションの最初の user 発話か。"""
    stripped = text.lstrip()
    if stripped.startswith(AUTOMATED_USER_PREFIXES) or T3_NOTICE_RE.match(stripped):
        return True
    if not (is_child and stripped.startswith(SUBAGENT_TASK_PREFIX)):
        return False
    return first or stripped.startswith(SUBAGENT_FOLLOWUP_PREFIXES) or bool(SUBAGENT_REVIVE_RE.match(stripped))


CAT_APPROVED, CAT_DENIED, CAT_TIMEOUT = "承認", "拒否", "時間切れ"
CAT_SAVED, CAT_FREE, CAT_UNKNOWN = "保留に保存", "確認なしで実行", "不明"
CAT_RULE_DENY, CAT_SESSION = "規則で拒否", "セッション承認で省略"
CATEGORIES = (
    CAT_APPROVED,
    CAT_DENIED,
    CAT_TIMEOUT,
    CAT_SAVED,
    CAT_FREE,
    CAT_RULE_DENY,
    CAT_SESSION,
    CAT_UNKNOWN,
)
# pi-permission-system の審査ログの場所。確認の有無の正本 (権限の方針では logs は deny だが、
# このスクリプトの中の読み取りは権限の判定の対象外なので、確認なしで読める)
REVIEW_LOG = "~/.pi/agent/extensions/pi-permission-system/logs/pi-permission-system-permission-review.jsonl"
_REVIEW_RESOLUTION = {
    "approved": CAT_APPROVED,
    "approved_for_session": CAT_APPROVED,
    "session_approved": CAT_SESSION,
    "denied_with_reason": CAT_DENIED,
    "confirmation_unavailable": CAT_TIMEOUT,
    "policy_denied": CAT_RULE_DENY,
}
MIN_PER_RULE = 20  # 規則あたりの件数の下限。未満は判断に使えない (CHG-0054 段 1)


def _result_text(message: dict) -> str:
    return text_of(message.get("content"))


def classify_result(message: dict) -> str | None:
    """確認の結果の区分を返す。確認に関係しない結果は None。

    ログに規則名は無い。見るのは guarded_action の details (auto / freeZone) と、「not approved」の文面の種類だけ。
    """
    text = _result_text(message)
    details = message.get("details") if isinstance(message.get("details"), dict) else {}
    if message.get("isError") or text.startswith("not approved"):
        if not text.startswith("not approved"):
            return None
        if "時間切れ" in text or "時間内に無かった" in text:
            return CAT_TIMEOUT
        if ("保留" in text and "保存した" in text) or "退避した" in text:
            return CAT_SAVED
        return CAT_DENIED
    if message.get("toolName") != "guarded_action":
        return None
    if "freeZone" in details or details.get("auto") is True:
        return CAT_FREE
    if details.get("auto") is False:
        return CAT_APPROVED
    return CAT_UNKNOWN  # 旧形式 (auto の記録が無い): 確認したか自由区かを区別できない


def scan_approvals(path: Path, since: str) -> dict[str, dict[str, int]]:
    """規則 (の代替) ごとの区分の件数。代替は `guarded_action:<action>`、action が無ければツール名。"""
    table: dict[str, Counter] = {}
    actions: dict[str, str] = {}
    lines = _read_jsonl_lines(path)
    if not lines:
        return {}
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("type") != "message":
            continue
        message = event.get("message")
        if not isinstance(message, dict):
            continue
        stamp = str(event.get("timestamp") or "")
        if since and stamp and stamp[:10] < since:
            continue
        if message.get("role") == "assistant":
            for call in calls_of(message):
                args = call_args(call)
                if call.get("name") == "guarded_action" and args.get("action"):
                    actions[str(call.get("id"))] = str(args["action"])
            continue
        if message.get("role") != "toolResult":
            continue
        category = classify_result(message)
        tool = str(message.get("toolName") or "")
        if category is None or not tool:
            continue
        details = message.get("details") if isinstance(message.get("details"), dict) else {}
        action = actions.get(str(message.get("toolCallId"))) or details.get("action")
        rule = f"{tool}:{action}" if tool == "guarded_action" and action else tool
        table.setdefault(rule, Counter())[category] += 1
    return {rule: dict(counts) for rule, counts in table.items()}


def scan_review_log(path: Path, since: str) -> dict[str, dict[str, int]]:
    """pi-permission-system の審査ログから、規則ごとの区分の件数を返す。

    規則の単位は `<surface>:<matchedPattern>`。matchedPattern が `*` は、許可リストに
    無く既定の ask に落ちたもの (許可・拒否の候補)。コマンドの文面などの値は読まない。
    """
    table: dict[str, Counter] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or not str(event.get("event", "")).startswith(
            "permission_request."
        ):
            continue
        category = _REVIEW_RESOLUTION.get(str(event.get("resolution") or ""))
        if category is None:
            continue
        stamp = str(event.get("timestamp") or "")
        if since and stamp and stamp[:10] < since:
            continue
        surface = str(event.get("surface") or event.get("toolName") or "?")
        pattern = str(event.get("matchedPattern") or "?")
        table.setdefault(f"{surface}:{pattern}", Counter())[category] += 1
    return {rule: dict(counts) for rule, counts in table.items()}


def merge_approvals(tables: list[dict]) -> dict:
    merged: dict[str, Counter] = {}
    for table in tables:
        for rule, counts in table.items():
            merged.setdefault(rule, Counter()).update(counts)
    rules = {}
    for rule, counts in sorted(merged.items(), key=lambda kv: -sum(kv[1].values())):
        total = sum(counts.values())
        rules[rule] = {
            "counts": {c: counts[c] for c in CATEGORIES if counts.get(c)},
            "total": total,
            "enough": total >= MIN_PER_RULE,
        }
    return {
        "min_per_rule": MIN_PER_RULE,
        "rule_basis": (
            "審査ログは surface:matchedPattern (`*` は既定の ask)。"
            "旧形式のセッションログは、guarded_action は action 名、それ以外はツール名で代替した"
        ),
        "rules": rules,
    }


def render_approvals(approvals: dict) -> str:
    floor = approvals["min_per_rule"]
    out = [
        "## 確認の結果 (承認・拒否・時間切れ)",
        "",
        f"- 規則の単位: {approvals['rule_basis']} (代替)",
        f"- 件数の下限: 規則あたり {floor} 件。未満は「下限未満 (判断に使えない)」",
        "- 区分: 確認なしで実行 = 自由区・自動許可 / 不明 = 旧形式で確認の有無を区別できない",
        "",
        "| 規則 | " + " | ".join(CATEGORIES) + " | 計 | 下限 |",
        "|" + " --- |" * (len(CATEGORIES) + 3),
    ]
    for rule, info in approvals["rules"].items():
        cells = []
        for c in CATEGORIES:
            n = info["counts"].get(c, 0)
            cells.append(f"{n} ({n * 100 // info['total']}%)" if n else "0")
        mark = "達成" if info["enough"] else "下限未満 (判断に使えない)"
        out.append(f"| `{rule}` | " + " | ".join(cells) + f" | {info['total']} | {mark} |")
    if not approvals["rules"]:
        out.append("| (なし) |" + " |" * (len(CATEGORIES) + 2))
    return "\n".join(out) + "\n"


# --- モデル別・subagent 役別の集計 ---


def discover_session_files(root: Path) -> list[Path]:
    """`~/.pi/agent/sessions` 配下の全セッション JSONL (入れ子の子セッション含む) を返す。"""
    if not root.is_dir():
        return []
    found: list[Path] = []
    for p in root.rglob("*.jsonl"):
        if not p.is_file():
            continue
        try:
            rel_parts = p.relative_to(root).parts
        except ValueError:
            rel_parts = p.parts
        if "subagent-artifacts" in rel_parts:
            continue
        found.append(p)
    return sorted(found)


def is_child_session_path(path: Path, root: Path | None = None) -> bool:
    """`--<path>--/<ts>_<uuid>/<child-run>/run-0/session.jsonl` のような子セッションかを判定する。"""
    if path.name == "session.jsonl" and path.parent.name.startswith("run-"):
        return True
    if root is not None:
        try:
            # `..` や相対指定で親子を取り違えないよう、同じ基準の絶対パスにそろえる
            rel = Path(os.path.abspath(path)).relative_to(os.path.abspath(root))
            return len(rel.parts) > 2
        except ValueError:
            pass
    return False


def load_subagent_defaults(settings_path: Path | None) -> dict:
    """`~/.pi/agent/settings.json` から subagents の既定モデル設定を読む (無ければ空)。"""
    if settings_path is None or not settings_path.is_file():
        return {}
    try:
        raw = json.loads(settings_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    sub = raw.get("subagents")
    if not isinstance(sub, dict):
        return {}
    by_provider: dict[str, dict[str, str]] = {}
    raw_by_prov = sub.get("agentOverridesByProvider")
    if isinstance(raw_by_prov, dict):
        for prov, mapping in raw_by_prov.items():
            if not isinstance(mapping, dict):
                continue
            entries: dict[str, str] = {}
            for agent_name, cfg in mapping.items():
                if isinstance(cfg, dict) and isinstance(cfg.get("model"), str) and cfg["model"].strip():
                    entries[str(agent_name)] = cfg["model"].strip()
            if entries:
                by_provider[str(prov)] = entries
    overrides: dict[str, str] = {}
    raw_overrides = sub.get("agentOverrides")
    if isinstance(raw_overrides, dict):
        for agent_name, cfg in raw_overrides.items():
            if isinstance(cfg, dict) and isinstance(cfg.get("model"), str) and cfg["model"].strip():
                overrides[str(agent_name)] = cfg["model"].strip()
    default_model = sub.get("defaultModel") if isinstance(sub.get("defaultModel"), str) else ""
    default_provider = sub.get("defaultProvider") if isinstance(sub.get("defaultProvider"), str) else ""
    return {
        "by_provider": by_provider,
        "overrides": overrides,
        "default_model": default_model.strip(),
        "default_provider": default_provider.strip(),
    }


def resolve_subagent_model(
    explicit_model: str,
    agent_name: str,
    parent_provider: str,
    parent_model: str,
    defaults: dict,
) -> tuple[str, str]:
    """(解決したモデル名, 由来 'explicit'|'configured'|'inherited'|'unknown') を返す。"""
    trimmed = explicit_model.strip()
    if trimmed and trimmed != "inherit":
        return trimmed, "explicit"
    if trimmed != "inherit" and defaults:
        prov_map = defaults.get("by_provider", {}).get(parent_provider, {})
        if agent_name in prov_map:
            return prov_map[agent_name], "configured"
        ov_map = defaults.get("overrides", {})
        if agent_name in ov_map:
            return ov_map[agent_name], "configured"
        def_model = defaults.get("default_model", "")
        if def_model:
            def_prov = defaults.get("default_provider", "") or parent_provider
            if "/" not in def_model and def_prov:
                return f"{def_prov}/{def_model}", "configured"
            return def_model, "configured"
    if parent_model and parent_model != "unknown":
        return parent_model, "inherited"
    return "unknown", "unknown"


def _format_model_id(provider: str, model: str) -> str:
    p = provider.strip()
    m = model.strip()
    if not m:
        return "unknown"
    if "/" in m or not p:
        return m
    return f"{p}/{m}"


def _extract_subagent_spawns(args: dict) -> list[tuple[str, str]]:
    """`subagent` ツール引数から `[(agent_name, explicit_model), ...]` を取り出す。管理アクションは空。
    旧版 (0.90 以前) の `action` / `workflow` 付きの呼び出しも、過去ログのために読む。"""
    if args.get("action"):
        return []
    top_model = str(args.get("model") or "") if isinstance(args.get("model"), str) else ""
    workflow = args.get("workflow")
    wf_args = args.get("args") if isinstance(args.get("args"), dict) else {}
    tasks = wf_args.get("tasks") if workflow == "parallel" and isinstance(wf_args.get("tasks"), list) else None
    if tasks is None and isinstance(args.get("tasks"), list):
        tasks = args.get("tasks")
    if isinstance(tasks, list):
        spawns: list[tuple[str, str]] = []
        for item in tasks:
            if not isinstance(item, dict):
                continue
            ag = str(item.get("agent") or "").strip()
            if not ag:
                continue
            item_model = str(item.get("model") or "") if isinstance(item.get("model"), str) else top_model
            spawns.append((ag, item_model))
        if spawns:
            return spawns
    agent_name = str(args.get("agent") or "").strip()
    if agent_name:
        return [(agent_name, top_model)]
    if workflow is True or (isinstance(workflow, str) and workflow.strip()):
        return [(WORKFLOW_NOTICE_AGENT, top_model)]
    return []


SUBAGENT_LAUNCH_TOOLS = ("subagent", "subagent_workflow")
# pi-subagents の workflow の完了通知 (`Background task completed: **workflow**`) が名乗る名前。
# 起動をこの名前で数えて、通知と同じキーで突き合わせる (workflow の名前ごとの内訳は出さない)
WORKFLOW_NOTICE_AGENT = "workflow"
# 背景起動の応答の目印 (行頭)。単発: `Async: <agent> [id]`、workflow: `Async workflow [id]`、
# 対話あり: `Detached.`、対話なし (`pi -p` など): `Detached non-interactive run`。
# 同期で返った出力の本文に同じ語が混じっても背景起動と取り違えないよう、行頭だけを見る。
# なお完了通知との突き合わせは agent 名ごとの先入れ先出し (従来どおり)。同名の起動が複数あり、
# 起動順と完了順が逆になると、モデル別の完了・失敗の帰属がずれうる (通知に起動を特定する id が無い単発も同じ)。
ASYNC_LAUNCH_RE = re.compile(r"^(?:Async: |Async workflow \[|Detached\.|Detached non-interactive run)", re.MULTILINE)


def _extract_workflow_launch(args: dict) -> list[tuple[str, str]]:
    """`subagent_workflow` ツール引数 (pi-subagents 0.91 以降) から `[("workflow", model)]` を取り出す。
    `validate: true` は検査だけで子を起こさないので空。"""
    if args.get("validate") is True:
        return []
    options = args.get("options") if isinstance(args.get("options"), dict) else {}
    model = options.get("model") if isinstance(options.get("model"), str) else ""
    return [(WORKFLOW_NOTICE_AGENT, model)]


def _parse_subagent_notices(text: str) -> list[tuple[str, str]]:
    """`custom_message` / `<pi_subagents_notice>` 文字列から `[(agent, status), ...]` を抽出する。"""
    found: list[tuple[str, str]] = []
    for m in SUBAGENT_SINGLE_NOTICE_RE.finditer(text):
        found.append((m.group(2).strip(), m.group(1).strip()))
    for m in SUBAGENT_WORKFLOW_CHILD_RE.finditer(text):
        found.append((m.group(2).strip(), m.group(1).strip()))
    for m in SUBAGENT_GROUPED_HEADER_RE.finditer(text):
        for ag in SUBAGENT_BOLD_AGENT_RE.findall(m.group(1)):
            found.append((ag.strip(), "completed"))
    return found


def _new_model_bucket() -> dict:
    return {
        "sessions": 0,
        "child_sessions": 0,
        "assistant_turns": 0,
        "user_turns": 0,
        "cued_user_turns": 0,
        "tool_calls": 0,
        "tool_errors": 0,
        "not_approved": 0,
        "error_streaks": 0,
        "switches_away": 0,
        "switches_away_after_friction": 0,
        "switches_to": 0,
        "smooth_sessions": 0,
        "thinking_levels": Counter(),
    }


def _new_subagent_bucket() -> dict:
    return {
        "launches": 0,
        "sessions": 0,
        "repeat_launches": 0,
        "tool_errors": 0,
        "completed": 0,
        "failed": 0,
        "stopped": 0,
        "paused": 0,
        "origins": Counter(),
    }


def scan_models_session(
    path: Path,
    since: str,
    defaults: dict | None = None,
    *,
    is_child: bool = False,
) -> dict:
    """1 セッション分のモデル別・モデル切替・subagent 役別・代表事例を集計する。"""
    defaults = defaults or {}
    lines = _read_jsonl_lines(path)
    if not lines:
        return {}

    per_model: dict[str, dict] = {}
    models_seen: set[str] = set()
    transitions: Counter = Counter()
    friction_transitions: Counter = Counter()
    subagents: dict[tuple[str, str], dict] = {}
    subagent_seen_in_session: Counter = Counter()
    subagent_call_map: dict[str, list[tuple[str, str]]] = {}
    pending_async_by_agent: dict[str, list[tuple[str, str]]] = {}

    examples_friction: list[dict] = []
    examples_switches: list[dict] = []
    examples_smooth: list[dict] = []

    current_model = "unknown"
    current_provider = ""
    current_thinking = ""
    last_physical_model = ""
    seen_user = False  # 期間外の発話も数える (--since で後続の「Task:」を起動依頼と取り違えないため)
    pending_initial_users = 0
    pending_initial_cues: list[tuple[str, str]] = []
    call_to_model: dict[str, str] = {}
    last_tools: list[str] = []
    streak_by_model_tool: Counter = Counter()
    friction_ttl = 0
    last_notice_source = ""
    last_notice_pairs: list[tuple[str, str]] = []
    first_stamp = ""
    last_stamp = ""
    in_window_events = 0

    def ensure_model(m: str) -> dict:
        if m not in per_model:
            per_model[m] = _new_model_bucket()
        return per_model[m]

    def ensure_subagent(agent_name: str, model_name: str) -> dict:
        key = (agent_name, model_name)
        if key not in subagents:
            subagents[key] = _new_subagent_bucket()
        return subagents[key]

    def apply_notice_outcomes(raw_notice: str, *, source: str) -> None:
        nonlocal last_notice_source, last_notice_pairs
        pairs = _parse_subagent_notices(raw_notice)
        if not pairs:
            return
        # custom_message と user ラッパーの両方に同一通知が連続記録された場合のみ二重計上を防ぐ
        if last_notice_source and last_notice_source != source and pairs == last_notice_pairs:
            last_notice_source = ""
            last_notice_pairs = []
            return
        last_notice_source = source
        last_notice_pairs = pairs
        for ag, status in pairs:
            queue = pending_async_by_agent.get(ag)
            if queue:
                target_key = queue.pop(0)
            else:
                target_key = (ag, "unknown(窓外起動)")
                ensure_subagent(*target_key)
            bucket = subagents[target_key]
            if status in ("completed", "failed", "stopped", "paused"):
                bucket[status] += 1

    for line in lines:
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        etype = event.get("type")
        stamp = str(event.get("timestamp") or "")
        in_window = not (since and stamp and stamp[:10] < since)

        if etype == "thinking_level_change":
            lvl = event.get("thinkingLevel")
            if isinstance(lvl, str) and lvl.strip():
                current_thinking = lvl.strip()
            continue

        if etype == "model_change":
            prov = str(event.get("provider") or "").strip()
            mid = str(event.get("modelId") or "").strip()
            new_model = _format_model_id(prov, mid)
            prev_model = last_physical_model or current_model
            if in_window and prev_model not in ("", "unknown") and new_model != "unknown" and prev_model != new_model:
                transitions[(prev_model, new_model)] += 1
                ensure_model(prev_model)["switches_away"] += 1
                ensure_model(new_model)["switches_to"] += 1
                after_fric = friction_ttl > 0
                if after_fric:
                    friction_transitions[(prev_model, new_model)] += 1
                    ensure_model(prev_model)["switches_away_after_friction"] += 1
                if len(examples_switches) < MAX_MODEL_EXAMPLES:
                    examples_switches.append(
                        {
                            "at": stamp,
                            "from_model": prev_model,
                            "to_model": new_model,
                            "after_friction": after_fric,
                            "after_tools": last_tools[-4:],
                        }
                    )
                friction_ttl = 0
            current_model = new_model
            current_provider = prov
            last_physical_model = new_model
            continue

        if etype == "custom_message":
            if in_window and event.get("customType") == "subagent-notify":
                apply_notice_outcomes(text_of(event.get("content")), source="custom_message")
            continue

        if etype != "message":
            continue
        message = event.get("message")
        if not isinstance(message, dict):
            continue
        role = message.get("role")

        if role == "assistant":
            prov = str(message.get("provider") or current_provider or "").strip()
            mid = str(message.get("model") or "").strip()
            eff_model = _format_model_id(prov, mid) if mid else current_model
            thinking = str(message.get("thinkingLevel") or current_thinking or "default").strip() or "default"
            current_model = eff_model
            if prov:
                current_provider = prov
            last_physical_model = eff_model

            calls = calls_of(message)
            for c in calls:
                cid = str(c.get("id") or "")
                if cid:
                    call_to_model[cid] = eff_model

            if not in_window:
                continue
            in_window_events += 1
            first_stamp = first_stamp or stamp
            last_stamp = stamp or last_stamp
            models_seen.add(eff_model)
            b = ensure_model(eff_model)
            if friction_ttl > 0:
                friction_ttl -= 1
            if pending_initial_users and eff_model != "unknown":
                b["user_turns"] += pending_initial_users
                for cue_stamp, cue_text in pending_initial_cues:
                    b["cued_user_turns"] += 1
                    friction_ttl = FRICTION_WINDOW_TURNS
                    if len(examples_friction) < MAX_MODEL_EXAMPLES:
                        examples_friction.append(
                            {
                                "at": cue_stamp,
                                "kind": "user_cue",
                                "model": eff_model,
                                "after_tools": [],
                                "text": _one_line_excerpt(cue_text),
                            }
                        )
                pending_initial_users = 0
                pending_initial_cues.clear()
            b["assistant_turns"] += 1
            b["thinking_levels"][thinking] += 1
            names = [str(c.get("name") or "") for c in calls]
            b["tool_calls"] += len(names)
            if names:
                last_tools = names

            for c in calls:
                cname = str(c.get("name") or "")
                if cname not in SUBAGENT_LAUNCH_TOOLS:
                    continue
                args = call_args(c)
                spawns = _extract_workflow_launch(args) if cname == "subagent_workflow" else _extract_subagent_spawns(args)
                if not spawns:
                    continue
                cid = str(c.get("id") or "")
                recorded_keys: list[tuple[str, str]] = []
                for ag_name, req_model in spawns:
                    resolved_model, origin = resolve_subagent_model(
                        req_model, ag_name, prov, eff_model, defaults
                    )
                    sb = ensure_subagent(ag_name, resolved_model)
                    sb["launches"] += 1
                    sb["origins"][origin] += 1
                    subagent_seen_in_session[(ag_name, resolved_model)] += 1
                    if subagent_seen_in_session[(ag_name, resolved_model)] == 1:
                        sb["sessions"] += 1
                    else:
                        sb["repeat_launches"] += 1
                    recorded_keys.append((ag_name, resolved_model))
                    pending_async_by_agent.setdefault(ag_name, []).append((ag_name, resolved_model))
                if cid:
                    subagent_call_map[cid] = recorded_keys

        elif role == "user":
            raw_text = text_of(message.get("content"))
            first, seen_user = not seen_user, True
            if in_window and "<pi_subagents_notice" in raw_text:
                apply_notice_outcomes(raw_text, source="user_wrapper")
            if is_automated_user_text(raw_text, is_child=is_child, first=first):
                continue
            if not in_window:
                continue
            in_window_events += 1
            first_stamp = first_stamp or stamp
            last_stamp = stamp or last_stamp
            target_model = last_physical_model or current_model
            if target_model == "unknown":
                pending_initial_users += 1
                if CUES.search(raw_text):
                    pending_initial_cues.append((stamp, raw_text))
                continue
            b = ensure_model(target_model)
            b["user_turns"] += 1
            if CUES.search(raw_text):
                b["cued_user_turns"] += 1
                friction_ttl = FRICTION_WINDOW_TURNS
                if len(examples_friction) < MAX_MODEL_EXAMPLES:
                    examples_friction.append(
                        {
                            "at": stamp,
                            "kind": "user_cue",
                            "model": target_model,
                            "after_tools": last_tools[-4:],
                            "text": _one_line_excerpt(raw_text),
                        }
                    )

        elif role == "toolResult":
            cid = str(message.get("toolCallId") or "")
            tname = str(message.get("toolName") or "")
            owner_model = call_to_model.get(cid) or last_physical_model or current_model
            if not in_window:
                continue
            in_window_events += 1
            first_stamp = first_stamp or stamp
            last_stamp = stamp or last_stamp
            b = ensure_model(owner_model)
            rtext = text_of(message.get("content"))
            is_err = bool(message.get("isError"))
            if is_err:
                b["tool_errors"] += 1
                friction_ttl = FRICTION_WINDOW_TURNS
                streak_by_model_tool[(owner_model, tname)] += 1
                if streak_by_model_tool[(owner_model, tname)] == 3:
                    b["error_streaks"] += 1
                    if len(examples_friction) < MAX_MODEL_EXAMPLES:
                        examples_friction.append(
                            {
                                "at": stamp,
                                "kind": "error_streak",
                                "model": owner_model,
                                "after_tools": [tname],
                                "text": _one_line_excerpt(f"{tname} 3連続失敗: {error_head(rtext)}"),
                            }
                        )
                if "not approved" in rtext or "Denied by policy" in rtext or "Nobody answered" in rtext:
                    b["not_approved"] += 1
                if tname in SUBAGENT_LAUNCH_TOOLS and cid in subagent_call_map:
                    for skey in subagent_call_map[cid]:
                        subagents[skey]["tool_errors"] += 1
                        # 起動自体が失敗したので async 完了待ちキューから取り除く
                        q = pending_async_by_agent.get(skey[0])
                        if q and skey in q:
                            q.remove(skey)
            else:
                streak_by_model_tool[(owner_model, tname)] = 0
                # 同期完了 (async でない直接返却) の場合、Detached 表示が無ければ completed として扱う
                if (
                    tname in SUBAGENT_LAUNCH_TOOLS
                    and cid in subagent_call_map
                    and not ASYNC_LAUNCH_RE.search(rtext)
                ):
                    for skey in subagent_call_map[cid]:
                        q = pending_async_by_agent.get(skey[0])
                        if q and skey in q:
                            q.remove(skey)
                            subagents[skey]["completed"] += 1

        elif role == "custom":
            if in_window and message.get("customType") == "subagent-notify":
                apply_notice_outcomes(text_of(message.get("content")), source="custom_message")

    if in_window_events == 0:
        return {}

    if pending_initial_users:
        b_unk = ensure_model("unknown")
        models_seen.add("unknown")
        b_unk["user_turns"] += pending_initial_users
        for cue_stamp, cue_text in pending_initial_cues:
            b_unk["cued_user_turns"] += 1
            if len(examples_friction) < MAX_MODEL_EXAMPLES:
                examples_friction.append(
                    {
                        "at": cue_stamp,
                        "kind": "user_cue",
                        "model": "unknown",
                        "after_tools": [],
                        "text": _one_line_excerpt(cue_text),
                    }
                )

    for m in models_seen:
        b = ensure_model(m)
        if is_child:
            b["child_sessions"] += 1
        else:
            b["sessions"] += 1

    # 良好事例 (親・子問わず単一モデルまた主モデルでツール呼出 >= 10、エラー <= 1、手戻り手がかり 0、3連続失敗 0)
    total_calls = sum(b["tool_calls"] for b in per_model.values())
    total_errs = sum(b["tool_errors"] for b in per_model.values())
    total_cues = sum(b["cued_user_turns"] for b in per_model.values())
    total_streaks = sum(b["error_streaks"] for b in per_model.values())
    is_smooth = (
        total_calls >= SMOOTH_MIN_TOOL_CALLS
        and total_errs <= SMOOTH_MAX_ERRORS
        and total_cues == 0
        and total_streaks == 0
        and len(transitions) == 0
    )
    if is_smooth and models_seen:
        # 最も assistant_turns が多い主モデルへ帰属
        primary_model = max(models_seen, key=lambda m: (per_model[m]["assistant_turns"], per_model[m]["tool_calls"]))
        per_model[primary_model]["smooth_sessions"] += 1
        examples_smooth.append(
            {
                "at": last_stamp or first_stamp,
                "model": primary_model,
                "is_child": is_child,
                "assistant_turns": per_model[primary_model]["assistant_turns"],
                "tool_calls": total_calls,
                "tool_errors": total_errs,
            }
        )

    serialized_models = {}
    for m, b in per_model.items():
        serialized_models[m] = {
            **{k: v for k, v in b.items() if k != "thinking_levels"},
            "thinking_levels": dict(b["thinking_levels"]),
        }

    serialized_subagents = {}
    for (ag, mod), sb in subagents.items():
        serialized_subagents[f"{ag}@{mod}"] = {
            "agent": ag,
            "model": mod,
            **{k: v for k, v in sb.items() if k != "origins"},
            "origins": dict(sb["origins"]),
        }

    return {
        "session_kind": "child" if is_child else "parent",
        "models": serialized_models,
        "transitions": {f"{src} -> {dst}": n for (src, dst), n in transitions.items()},
        "friction_transitions": {
            f"{src} -> {dst}": n for (src, dst), n in friction_transitions.items()
        },
        "subagents": serialized_subagents,
        "examples": {
            "friction": examples_friction,
            "switches": examples_switches,
            "smooth": examples_smooth,
        },
    }


def _rate(num: int, den: int) -> float:
    return round(num / den, 4) if den > 0 else 0.0


def merge_models(results: list[dict]) -> dict:
    """複数セッションの `scan_models_session` 結果を統合する。"""
    models_acc: dict[str, dict] = {}
    transitions: Counter = Counter()
    friction_transitions: Counter = Counter()
    subagents_acc: dict[str, dict] = {}
    ex_friction: list[dict] = []
    ex_switches: list[dict] = []
    ex_smooth: list[dict] = []
    parent_sessions = 0
    child_sessions = 0

    for r in results:
        if not r:
            continue
        if r.get("session_kind") == "child":
            child_sessions += 1
        else:
            parent_sessions += 1
        for m, data in r.get("models", {}).items():
            target = models_acc.setdefault(m, _new_model_bucket())
            for k in (
                "sessions",
                "child_sessions",
                "assistant_turns",
                "user_turns",
                "cued_user_turns",
                "tool_calls",
                "tool_errors",
                "not_approved",
                "error_streaks",
                "switches_away",
                "switches_away_after_friction",
                "switches_to",
                "smooth_sessions",
            ):
                target[k] += int(data.get(k, 0))
            target["thinking_levels"].update(data.get("thinking_levels", {}))
        transitions.update(r.get("transitions", {}))
        friction_transitions.update(r.get("friction_transitions", {}))
        for key, sb in r.get("subagents", {}).items():
            st = subagents_acc.get(key)
            if st is None:
                st = {
                    "agent": sb["agent"],
                    "model": sb["model"],
                    **_new_subagent_bucket(),
                }
                subagents_acc[key] = st
            for k in (
                "launches",
                "sessions",
                "repeat_launches",
                "tool_errors",
                "completed",
                "failed",
                "stopped",
                "paused",
            ):
                st[k] += int(sb.get(k, 0))
            st["origins"].update(sb.get("origins", {}))
        exs = r.get("examples", {})
        ex_friction.extend(exs.get("friction", []))
        ex_switches.extend(exs.get("switches", []))
        ex_smooth.extend(exs.get("smooth", []))

    models_out: dict[str, dict] = {}
    sorted_models = sorted(
        models_acc.items(),
        key=lambda kv: (-kv[1]["assistant_turns"], -kv[1]["tool_calls"], kv[0]),
    )
    for m, b in sorted_models:
        turns = b["assistant_turns"]
        calls = b["tool_calls"]
        errs = b["tool_errors"]
        uturns = b["user_turns"]
        cues = b["cued_user_turns"]
        models_out[m] = {
            "sessions": b["sessions"],
            "child_sessions": b["child_sessions"],
            "assistant_turns": turns,
            "user_turns": uturns,
            "cued_user_turns": cues,
            "cue_rate": _rate(cues, uturns),
            "tool_calls": calls,
            "tool_errors": errs,
            "tool_error_rate": _rate(errs, calls),
            "not_approved": b["not_approved"],
            "error_streaks": b["error_streaks"],
            "switches_away": b["switches_away"],
            "switches_away_after_friction": b["switches_away_after_friction"],
            "switches_to": b["switches_to"],
            "smooth_sessions": b["smooth_sessions"],
            "thinking_levels": dict(b["thinking_levels"].most_common()),
            "enough": turns >= MIN_PER_MODEL_TURNS,
        }

    subagents_out: dict[str, dict] = {}
    sorted_subs = sorted(
        subagents_acc.items(),
        key=lambda kv: (-kv[1]["launches"], kv[0]),
    )
    for key, sb in sorted_subs:
        launches = sb["launches"]
        failures = sb["tool_errors"] + sb["failed"]
        subagents_out[key] = {
            "agent": sb["agent"],
            "model": sb["model"],
            "launches": launches,
            "sessions": sb["sessions"],
            "repeat_launches": sb["repeat_launches"],
            "completed": sb["completed"],
            "failed": sb["failed"],
            "stopped": sb["stopped"],
            "paused": sb["paused"],
            "tool_errors": sb["tool_errors"],
            "failure_rate": _rate(failures, launches),
            "origins": dict(sb["origins"].most_common()),
            "enough": launches >= MIN_PER_SUBAGENT_CALLS,
        }

    transitions_out = []
    for pair, count in transitions.most_common():
        src, _, dst = pair.partition(" -> ")
        transitions_out.append(
            {
                "from": src,
                "to": dst,
                "count": count,
                "after_friction": friction_transitions.get(pair, 0),
            }
        )

    ex_friction.sort(key=lambda x: str(x.get("at") or ""), reverse=True)
    ex_switches.sort(key=lambda x: str(x.get("at") or ""), reverse=True)
    ex_smooth.sort(key=lambda x: (int(x.get("tool_calls") or 0), str(x.get("at") or "")), reverse=True)

    return {
        "thresholds": {
            "min_per_model_turns": MIN_PER_MODEL_TURNS,
            "min_per_subagent_calls": MIN_PER_SUBAGENT_CALLS,
            "smooth_min_tool_calls": SMOOTH_MIN_TOOL_CALLS,
            "smooth_max_errors": SMOOTH_MAX_ERRORS,
        },
        "session_counts": {
            "parent": parent_sessions,
            "child": child_sessions,
            "total": parent_sessions + child_sessions,
        },
        "models": models_out,
        "model_transitions": transitions_out,
        "subagents": subagents_out,
        "examples": {
            "friction": ex_friction[:MAX_MODEL_EXAMPLES],
            "switches": ex_switches[:MAX_MODEL_EXAMPLES],
            "smooth_count": sum(b["smooth_sessions"] for b in models_acc.values()),
            "smooth": ex_smooth[:MAX_MODEL_EXAMPLES],
        },
    }


def render_models(summary: dict, since: str = "") -> str:
    th = summary["thresholds"]
    sc = summary["session_counts"]
    smooth_total = summary["examples"]["smooth_count"]
    out = [
        "## モデル別・subagent 役別の集計",
        "",
        f"- 対象セッション: 計 {sc['total']} 件 (親 {sc['parent']} 件 / subagent 子 {sc['child']} 件) / 期間: {since or '全期間'}",
        (
            f"- サンプル下限: モデルあたり assistant {th['min_per_model_turns']} ターン、"
            f"subagent あたり起動 {th['min_per_subagent_calls']} 回 (未満は「参考値」・少数件で優劣を断定しない)"
        ),
        (
            f"- 良好完了セッション定義: ツール呼出 {th['smooth_min_tool_calls']} 回以上・"
            f"エラー {th['smooth_max_errors']} 回以下・手戻り手がかり 0・3連続失敗 0・途中モデル切替なし "
            f"(計 {smooth_total} 件)"
        ),
        "",
        "### モデル別指標",
        "",
        (
            "| モデル | 親/子セッション | 思考レベル内訳 | assistant ターン | ツール呼出 | "
            "エラー (率) | 3連続失敗 | 手戻り発話 (率) | 切替離脱 (摩擦後) | 良好完了 | 判定 |"
        ),
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for model, info in summary["models"].items():
        tl = ", ".join(f"{k}:{v}" for k, v in info["thinking_levels"].items()) or "-"
        err_pct = f"{info['tool_errors']} ({info['tool_error_rate'] * 100:.1f}%)"
        cue_pct = (
            f"{info['cued_user_turns']}/{info['user_turns']} ({info['cue_rate'] * 100:.1f}%)"
            if info["user_turns"]
            else "0/0 (-)"
        )
        sw = f"{info['switches_away']} ({info['switches_away_after_friction']})"
        mark = "達成" if info["enough"] else "参考値 (少数)"
        out.append(
            f"| `{model}` | {info['sessions']}/{info['child_sessions']} | {tl} | "
            f"{info['assistant_turns']} | {info['tool_calls']} | {err_pct} | "
            f"{info['error_streaks']} | {cue_pct} | {sw} | {info['smooth_sessions']} | {mark} |"
        )
    if not summary["models"]:
        out.append("| (なし) | - | - | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - |")

    out += [
        "",
        "### セッション途中のモデル切替 (`model_change`)",
        "",
        "| 切替元 → 切替先 | 回数 | うち直前に摩擦(エラー/訂正)あり |",
        "| --- | --- | --- |",
    ]
    for tr in summary["model_transitions"]:
        out.append(f"| `{tr['from']}` → `{tr['to']}` | {tr['count']} | {tr['after_friction']} |")
    if not summary["model_transitions"]:
        out.append("| (なし) | 0 | 0 |")

    out += [
        "",
        "### subagent 役×モデル別の起動結果",
        "",
        (
            "| 役 (`agent`) | モデル | 起動回数 | セッション数 | 同一セッション再呼出 | "
            "完了通知 | 失敗/エラー (率) | 停止/一時停止 | 解決由来 | 判定 |"
        ),
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for info in summary["subagents"].values():
        fails = info["failed"] + info["tool_errors"]
        fail_str = f"{fails} ({info['failure_rate'] * 100:.1f}%)"
        sp = f"{info['stopped']}/{info['paused']}"
        orig = ", ".join(f"{k}:{v}" for k, v in info["origins"].items()) or "-"
        mark = "達成" if info["enough"] else "参考値 (少数)"
        out.append(
            f"| `{info['agent']}` | `{info['model']}` | {info['launches']} | {info['sessions']} | "
            f"{info['repeat_launches']} | {info['completed']} | {fail_str} | {sp} | {orig} | {mark} |"
        )
    if not summary["subagents"]:
        out.append("| (なし) | - | 0 | 0 | 0 | 0 | 0 | 0/0 | - | - |")

    out += ["", "### 代表事例 (伏せ字済み・上限付き)", ""]
    ex = summary["examples"]
    if ex["switches"]:
        out.append("- **モデル切替**:")
        for item in ex["switches"][:10]:
            tag = "摩擦後" if item["after_friction"] else "通常"
            tools = ", ".join(item["after_tools"]) or "-"
            out.append(
                f"  - {str(item['at'])[:16]} `{item['from_model']}` → `{item['to_model']}` ({tag}, 直前ツール: {tools})"
            )
    if ex["friction"]:
        out.append("- **手戻り・連続失敗**:")
        for item in ex["friction"][:10]:
            tools = ", ".join(item["after_tools"]) or "-"
            out.append(
                f"  - {str(item['at'])[:16]} [{item['kind']}] `{item['model']}` (直前ツール: {tools}): {item['text']}"
            )
    if ex["smooth"]:
        out.append("- **良好完了セッション (上位)**:")
        for item in ex["smooth"][:10]:
            kind = "子" if item["is_child"] else "親"
            out.append(
                f"  - {str(item['at'])[:16]} ({kind}) `{item['model']}`: "
                f"assistant {item['assistant_turns']} ターン / ツール {item['tool_calls']} 回 / エラー {item['tool_errors']} 回"
            )
    if not (ex["switches"] or ex["friction"] or ex["smooth"]):
        out.append("- なし")

    return "\n".join(out) + "\n"


def scan_session(
    path: Path,
    since: str,
    defaults: dict | None = None,
    *,
    is_child: bool = False,
) -> dict:
    metrics: Counter = Counter()
    errors: Counter = Counter()
    errors_by_tool: Counter = Counter()
    denies_by_tool: Counter = Counter()
    excerpts: list[dict] = []
    last_tools: list[str] = []
    streak: Counter = Counter()
    seen_user = False  # 期間外の発話も数える
    lines = _read_jsonl_lines(path)
    if not lines:
        return {}
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("type") != "message":
            continue
        message = event.get("message")
        if not isinstance(message, dict):
            continue
        stamp = str(event.get("timestamp") or "")
        role = message.get("role")
        first = role == "user" and not seen_user
        seen_user = seen_user or first
        if since and stamp and stamp[:10] < since:
            continue
        if role == "user":
            text = text_of(message.get("content"))
            if is_automated_user_text(text, is_child=is_child, first=first):
                continue
            metrics["user_turns"] += 1
            if CUES.search(text) and len(excerpts) < MAX_EXCERPTS:
                excerpts.append(
                    {
                        "at": stamp,
                        "text": _one_line_excerpt(text),
                        "after_tools": last_tools[-4:],
                    }
                )
        elif role == "assistant":
            metrics["assistant_turns"] += 1
            names = [str(c.get("name") or "") for c in calls_of(message)]
            metrics["tool_calls"] += len(names)
            if names:
                last_tools = names
        elif role == "toolResult":
            name = str(message.get("toolName") or "")
            text = text_of(message.get("content"))
            if message.get("isError"):
                metrics["tool_errors"] += 1
                errors_by_tool[name] += 1
                errors[error_head(text)] += 1
                streak[name] += 1
                if streak[name] == 3:
                    metrics["error_streaks"] += 1  # 同じツールが 3 回続けて失敗
                if "not approved" in text:
                    metrics["not_approved"] += 1
                    denies_by_tool[name] += 1
            else:
                streak[name] = 0
    routing = measure_routing.analyze(path, since)
    for key, value in routing.items():
        metrics[f"routing.{key}"] += value
    return {
        "metrics": dict(metrics),
        "errors_by_tool": dict(errors_by_tool),
        "top_errors": errors.most_common(8),
        "denies_by_tool": dict(denies_by_tool),
        "excerpts": excerpts,
        "approvals": scan_approvals(path, since),
        "models_session": scan_models_session(path, since, defaults, is_child=is_child),
    }


def merge(results: list[dict]) -> dict:
    metrics: Counter = Counter()
    by_tool: Counter = Counter()
    denies: Counter = Counter()
    top: Counter = Counter()
    excerpts: list[dict] = []
    for r in results:
        metrics.update(r.get("metrics", {}))
        by_tool.update(r.get("errors_by_tool", {}))
        denies.update(r.get("denies_by_tool", {}))
        for head, n in r.get("top_errors", []):
            top[head] += n
        excerpts.extend(r.get("excerpts", []))
    return {
        "metrics": dict(metrics),
        "errors_by_tool": dict(by_tool.most_common()),
        "denies_by_tool": dict(denies.most_common()),
        "top_errors": top.most_common(15),
        "excerpts": excerpts[:MAX_EXCERPTS],
        "approvals": merge_approvals([r.get("approvals", {}) for r in results]),
        "models": merge_models([r.get("models_session", {}) for r in results]),
    }


def render(total: dict, sessions: int, since: str) -> str:
    m = total["metrics"]
    out = [
        "# 不満・摩擦の手がかり (試作の出力。リポジトリには置かない)",
        "",
        f"- セッション: {sessions} 件 / 期間: {since or '全期間'} / 利用者の発話: {m.get('user_turns', 0)} 件",
        f"- ツールの呼び出し: {m.get('tool_calls', 0)} 件 / エラー: {m.get('tool_errors', 0)} 件"
        f" / 承認されなかった実行: {m.get('not_approved', 0)} 件 / 同じツールが 3 回続けて失敗: {m.get('error_streaks', 0)} 件",
        f"- 投稿・コミットの bash の直接実行: {m.get('routing.publish_calls', 0)} 件"
        f" (うち直前に ask で承認を取った: {m.get('routing.publish_after_ask', 0)} 件。二重承認の候補)",
        "",
        "## エラーが多いツール",
        "",
    ]
    out += [f"- `{k}`: {v}" for k, v in total["errors_by_tool"].items()] or ["- なし"]
    out += ["", "## 承認されなかった実行が多いツール", ""]
    out += [f"- `{k}`: {v}" for k, v in total["denies_by_tool"].items()] or ["- なし"]
    out += ["", "## 同じ形のエラー (数字は N に置換)", ""]
    out += [f"- {n} 件: {head}" for head, n in total["top_errors"]] or ["- なし"]
    out += ["", "## 利用者の発話の抜粋 (不満・訂正・手間の手がかり。偽陽性を含む)", ""]
    for e in total["excerpts"]:
        out.append(
            f"- {e['at'][:16]} (直前のツール: {', '.join(e['after_tools']) or '-'}): {e['text']}"
        )
    if not total["excerpts"]:
        out.append("- なし")
    if "models" in total:
        out += ["", render_models(total["models"], since).rstrip("\n")]
    out += ["", render_approvals(total["approvals"]).rstrip("\n")]
    return "\n".join(out) + "\n"


def _select_files(root: Path, session_arg: str, *, include_children: bool) -> list[Path]:
    if session_arg == "latest":
        top = sorted(root.glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime)
        return top[-1:]
    if session_arg:
        return [Path(session_arg).expanduser()]
    if include_children:
        return discover_session_files(root)
    return sorted(root.glob("*/*.jsonl"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default="~/.pi/agent/sessions")
    parser.add_argument("--since", default="")
    parser.add_argument("--session", default="", help="latest か、セッションのファイル。省略で全件")
    parser.add_argument("--out", default=".tmp/friction")
    parser.add_argument(
        "--approvals",
        action="store_true",
        help="確認の結果の表だけを標準出力へ出す (ファイルは書かない)",
    )
    parser.add_argument(
        "--models",
        action="store_true",
        help="モデル別・subagent 役別の集計だけを標準出力へ出す (ファイルは書かない)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="--approvals または --models の出力を JSON にする",
    )
    parser.add_argument(
        "--review-log",
        default=REVIEW_LOG,
        help="--approvals が読む審査ログ。none で読まない",
    )
    parser.add_argument(
        "--settings",
        default=SETTINGS_FILE,
        help="--models が subagents 既定モデルの解決に読む settings.json。none で読まない",
    )
    args = parser.parse_args(argv)
    root = Path(args.root).expanduser()

    if args.approvals and args.models:
        print("--approvals と --models は同時に指定できません。別々に実行してください。", file=sys.stderr)
        return 2

    if args.approvals:
        files = _select_files(root, args.session, include_children=False)
        tables = [scan_approvals(p, args.since) for p in files]
        if args.review_log != "none":
            tables.append(scan_review_log(Path(args.review_log).expanduser(), args.since))
        approvals = merge_approvals(tables)
        if args.json:
            print(json.dumps(approvals, ensure_ascii=False, indent=1))
        else:
            print(render_approvals(approvals), end="")
        return 0

    defaults = (
        {}
        if args.settings == "none"
        else load_subagent_defaults(Path(args.settings).expanduser())
    )

    if args.models:
        files = _select_files(root, args.session, include_children=True)
        model_results = [
            scan_models_session(
                p,
                args.since,
                defaults,
                is_child=is_child_session_path(p, root),
            )
            for p in files
        ]
        summary = merge_models(model_results)
        if args.json:
            print(json.dumps(summary, ensure_ascii=False, indent=1))
        else:
            print(render_models(summary, args.since), end="")
        return 0

    top_files = _select_files(root, args.session, include_children=False)
    scanned = [
        scan_session(p, args.since, defaults, is_child=is_child_session_path(p, root))
        for p in top_files
    ]
    total = merge(scanned)
    if not args.session:
        all_files = _select_files(root, "", include_children=True)
        child_files = [p for p in all_files if is_child_session_path(p, root)]
        if child_files:
            child_models = [
                scan_models_session(p, args.since, defaults, is_child=True) for p in child_files
            ]
            total["models"] = merge_models(
                [r.get("models_session", {}) for r in scanned] + child_models
            )

    out_dir = Path(args.out) / dt.date.today().isoformat()
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(
        json.dumps(total, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    (out_dir / "report.md").write_text(render(total, len(top_files), args.since), encoding="utf-8")
    print(
        f"{out_dir}/report.md を書いた (セッション {len(top_files)} 件、抜粋 {len(total['excerpts'])} 件)"
    )
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
