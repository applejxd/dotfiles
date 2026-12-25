"""2 層設定ローダ。標準ライブラリ（`tomllib`）のみ。厳格バリデーション（fail-closed）。

優先順（先に見つかった層をそのまま使い、層をまたいで値を混ぜない）:

1. repo 内 `.github/tachy.toml`（`source = "repo"`）
2. ローカル `~/.config/tachy/repos.toml`（`[repos."<host>/<owner>/<repo>"]` か `[repos."<owner>/<repo>"]`。
   環境変数 `TACHY_REPOS_CONFIG` で場所を差し替えられる。`source = "local"`）
3. 機プロファイル既定（`source = "default"`）: 環境変数 `TACHY_DEFAULT_TIER` ＞ `~/.config/tachy/config.toml`
   （環境変数 `TACHY_CONFIG` で差し替え）の `default_tier` ＞ 既定 `"fast"`。

未知キー・型違い・未知の enum 値・空文字列・不正なブランチ名・壊れた TOML は、黙って既定へ戻さず `FlowError` で止める
（設定の書き間違いでティアが静かに格下げされるのを防ぐ）。repos.toml は、照合した repo のエントリだけを検証する
（ただし、大文字小文字を畳むと同じになる重複キーは、先勝ちにせず全体を拒否する）。

信頼境界: repo 内設定は作業ブランチで書き換えられうるため、秘密の場所（`token_path`・`app_config`・`app_pem`）は書けない
（ローカル設定だけ）。repo 内設定で GitHub App を指すには、安全なプロファイル名 `app_profile`（`^[a-z0-9][a-z0-9._-]*$`）だけを書き、
実体は `~/.config/<app_profile>/{app.json,app.pem}` へ固定で解決する（auth.py）。
認証まわりのキーは `[auth]` 表（`mode`・`app_profile`・`app_config`・`app_pem`・`token_path`）でも書ける（平坦な `auth_mode` 等の別名）。
ティア・認証・ゲートの組み合わせの不変条件（strict は github-app 認証、checked は 3 色ゲート）も、ここで強制する。
"""
from __future__ import annotations

import os
import re
import stat
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .common import FlowError, ensure_no_symlink_path, valid_branch_name

TIERS = ("fast", "checked", "strict")
GATES = ("none", "three-color", "codeowners")
AUTH_MODES = ("user", "github-app")
DEFAULT_TIER = "fast"
CI_POLICIES = ("auto", "required", "disabled")
DEFAULT_CI_POLICY = "auto"

REPO_CONFIG_REL = ".github/tachy.toml"
LOCAL_REPOS_DEFAULT = "~/.config/tachy/repos.toml"
MACHINE_CONFIG_DEFAULT = "~/.config/tachy/config.toml"

_TIER_GATE = {"fast": "none", "checked": "three-color", "strict": "codeowners"}
_TIER_AUTH = {"fast": "user", "checked": "user", "strict": "github-app"}

# ファイル 1 件（repo 内設定・repos.toml の 1 エントリ）に書けるキー
FILE_KEYS = frozenset({
    "tier", "base_branch", "branch_prefix", "auto_merge", "require_peer_review", "gate", "auth_mode", "app_profile",
    "app_config", "app_pem", "token_path", "ci_policy",
})
# `[auth]` 表の中に書けるキー（平坦なキーへの別名）。`mode` は `auth_mode` の別名
AUTH_TABLE_KEYS = {"mode": "auth_mode", "app_profile": "app_profile", "app_config": "app_config", "app_pem": "app_pem",
                   "token_path": "token_path"}
_BOOL_KEYS = ("auto_merge", "require_peer_review")
_PATH_KEYS = ("app_config", "app_pem", "token_path")
APP_PROFILE_RE = re.compile(r"[a-z0-9][a-z0-9._-]*")


@dataclass(frozen=True)
class TachyConfig:
    """解決済みの設定。`source` は解決した層（repo / local / default）、`source_path` はその設定元のパス。"""

    tier: str
    base_branch: str | None
    auto_merge: bool
    require_peer_review: bool
    gate: str
    auth_mode: str
    app_config: str | None
    app_pem: str | None
    token_path: str | None
    source: str
    source_path: str | None = None
    branch_prefix: str | None = None
    app_profile: str | None = None
    ci_policy: str = DEFAULT_CI_POLICY

    def describe_source(self) -> str:
        return self.source if not self.source_path else f"{self.source}（{self.source_path}）"


# ---------------------------------------------------------------------------
# 読み込みと検証
# ---------------------------------------------------------------------------

def _is_absent(path: Path, what: str) -> bool:
    """存在しなければ True。ディレクトリ・壊れた symlink など通常ファイルでないものは「不在」扱いせず拒否する。"""
    if not os.path.lexists(path):
        return True
    if not path.is_file():
        raise FlowError(f"{what}（{path}）が通常のファイルではありません（ディレクトリ・壊れた symlink など）")
    return False


def _read_toml(path: Path, what: str) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise FlowError(f"{what}（{path}）を読めません: {e}") from None
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise FlowError(f"{what}（{path}）の TOML が壊れています: {e}") from None


def _expect_choice(where: str, key: str, value: Any, choices: Sequence[str]) -> str:
    if not isinstance(value, str):
        raise FlowError(f"{where}: {key} は文字列で指定してください（{', '.join(choices)}）: {value!r}")
    if value not in choices:
        raise FlowError(f"{where}: {key} の値 {value!r} は使えません（{', '.join(choices)}）")
    return value


def _has_parent_ref(value: str) -> bool:
    return ".." in re.split(r"[\\/]", value)


def _check_ci_policy(where: str, policy: str, tier: str, auto_merge: bool) -> None:
    if policy == "disabled" and (tier != "checked" or auto_merge is not False):
        raise FlowError(f'{where}: ci_policy = "disabled" は tier = "checked" かつ auto_merge = false のときだけ使えます')


def validate_entry(where: str, data: Mapping[str, Any], *, layer: str = "local") -> dict[str, Any]:
    """設定 1 件を検証し、正規化した dict を返す。`tier` は必須。

    layer は "repo"（repo 内設定。作業ブランチで書き換えられうる）か "local"（ローカル設定）。
    repo 層では `token_path`（秘密の場所）を書けない。`app_config` / `app_pem` は全層で `..` を含められない。
    """
    data = _flatten_auth(where, data)
    unknown = sorted(set(data) - FILE_KEYS)
    if unknown:
        raise FlowError(f"{where}: 未知のキー {', '.join(map(repr, unknown))}（使えるキー: {', '.join(sorted(FILE_KEYS))}）")
    if "tier" not in data:
        raise FlowError(f"{where}: tier が未指定です（{', '.join(TIERS)} のどれかを明示してください）")
    out: dict[str, Any] = {"tier": _expect_choice(where, "tier", data["tier"], TIERS)}
    if "gate" in data:
        out["gate"] = _expect_choice(where, "gate", data["gate"], GATES)
    if "auth_mode" in data:
        out["auth_mode"] = _expect_choice(where, "auth_mode", data["auth_mode"], AUTH_MODES)
    for key in _BOOL_KEYS:
        if key in data:
            if type(data[key]) is not bool:
                raise FlowError(f"{where}: {key} は true / false で指定してください: {data[key]!r}")
            out[key] = data[key]
    if "ci_policy" in data:
        out["ci_policy"] = _expect_choice(where, "ci_policy", data["ci_policy"], CI_POLICIES)
        # auto_merge が未指定なら、機プロファイルを含む既定値の解決後に再検査する。
        _check_ci_policy(where, out["ci_policy"], out["tier"], out.get("auto_merge", False))
    if "base_branch" in data:
        name = data["base_branch"]
        if not isinstance(name, str) or not name.strip():
            raise FlowError(f"{where}: base_branch は空でない文字列で指定してください: {name!r}")
        if not valid_branch_name(name):
            raise FlowError(f"{where}: base_branch {name!r} は不正なブランチ名です（先頭 `-`・`..`・空白・末尾 `/` などは使えません）")
        out["base_branch"] = name
    if "branch_prefix" in data:
        prefix = data["branch_prefix"]
        if not isinstance(prefix, str) or not prefix.strip():
            raise FlowError(f"{where}: branch_prefix は空でない文字列で指定してください（例: \"ai/\"）: {prefix!r}")
        if not valid_branch_name(prefix + "x"):
            raise FlowError(f"{where}: branch_prefix {prefix!r} は不正です（先頭 `-`・`..`・空白・`//` などは使えません）")
        out["branch_prefix"] = prefix
    if "app_profile" in data:
        profile = data["app_profile"]
        if (not isinstance(profile, str) or not APP_PROFILE_RE.fullmatch(profile) or ".." in profile or len(profile) > 64
                or profile.endswith(".")):
            raise FlowError(f"{where}: app_profile は英小文字・数字・`.`・`_`・`-` だけの安全な名前で指定してください"
                            f"（先頭は英小文字か数字。例: \"dotfiles-ai\"）: {profile!r}")
        out["app_profile"] = profile
    for key in _PATH_KEYS:
        if key in data:
            value = data[key]
            if not isinstance(value, str) or not value.strip() or "\0" in value:
                raise FlowError(f"{where}: {key} は空でない文字列（パス）で指定してください: {value!r}")
            if key in ("app_config", "app_pem") and _has_parent_ref(value):
                raise FlowError(f"{where}: {key} に `..` を含められません: {value!r}")
            if key in ("token_path", "app_config", "app_pem") and layer == "repo":
                hint = "app_profile（安全なプロファイル名）で指定するか、" if key != "token_path" else ""
                raise FlowError(f"{where}: {key} は repo 内設定に書けません（秘密の場所は作業ブランチで書き換えられるため、{hint}"
                                "ローカル設定 ~/.config/tachy/repos.toml だけに書いてください）")
            out[key] = value
    return out


def _flatten_auth(where: str, data: Mapping[str, Any]) -> dict[str, Any]:
    """`[auth]` 表を平坦なキーへ展開する。表と平坦なキーで同じ項目を二重に指定したら拒否する。"""
    if "auth" not in data:
        return dict(data)
    table = data["auth"]
    if not isinstance(table, dict):
        raise FlowError(f"{where}: auth は表（[auth]）で書いてください: {table!r}")
    unknown = sorted(set(table) - set(AUTH_TABLE_KEYS))
    if unknown:
        raise FlowError(f"{where}: [auth] の未知のキー {', '.join(map(repr, unknown))}（使えるキー: {', '.join(sorted(AUTH_TABLE_KEYS))}）")
    flat = {k: v for k, v in data.items() if k != "auth"}
    for key, value in table.items():
        target = AUTH_TABLE_KEYS[key]
        if target in flat:
            raise FlowError(f"{where}: {target} が平坦なキーと [auth] の両方に書かれています（どちらか一方にしてください）")
        flat[target] = value
    return flat


def resolve_machine_tier(env: Mapping[str, str], home: Path) -> tuple[str, str | None]:
    """(機プロファイルの既定ティア, 出所)。環境変数 ＞ config.toml の default_tier ＞ fast。"""
    raw = env.get("TACHY_DEFAULT_TIER")
    if raw is not None:  # 設定されているなら、空・空白だけでも未指定扱いにせず検証する
        return _expect_choice("環境変数 TACHY_DEFAULT_TIER", "tier", raw.strip() if raw.strip() else raw, TIERS), "env:TACHY_DEFAULT_TIER"
    explicit = env.get("TACHY_CONFIG")
    path = Path(explicit).expanduser() if explicit else _under_home(MACHINE_CONFIG_DEFAULT, home)
    if _is_absent(path, "機設定"):
        if explicit:
            raise FlowError(f"TACHY_CONFIG が指す機設定ファイルがありません: {path}")
        return DEFAULT_TIER, None
    data = _read_toml(path, "機設定")
    unknown = sorted(set(data) - {"default_tier"})
    if unknown:
        raise FlowError(f"機設定（{path}）: 未知のキー {', '.join(map(repr, unknown))}（使えるキー: default_tier）")
    if "default_tier" not in data:
        return DEFAULT_TIER, str(path)
    return _expect_choice(f"機設定（{path}）", "default_tier", data["default_tier"], TIERS), str(path)


def _under_home(spec: str, home: Path) -> Path:
    return home / spec[2:] if spec.startswith("~/") else Path(spec).expanduser()


def check_invariants(where: str, tier: str, gate: str, auth_mode: str, require_peer_review: bool = False) -> None:
    """ティア・ゲート・認証の組み合わせの不変条件（単調非弱体化）。明示の設定でも、格下げになる組み合わせは拒否する。"""
    if tier == "strict" and (auth_mode != "github-app" or gate != "codeowners"):
        # strict + three-color は、CODEOWNERS 検問・branch_prefix を素通りするため、複合ゲートを実装するまで拒否する
        raise FlowError(f"{where}: strict ティアは auth_mode = \"github-app\" かつ gate = \"codeowners\" でなければなりません"
                        f"（指定: auth_mode={auth_mode!r}, gate={gate!r}。複合ゲートは未実装のため three-color は併用できません）")
    if tier == "strict" and require_peer_review:
        # strict の gate（codeowners）には同僚レビューの強制が無い。強制できないのに true と書ける状態を作らない
        raise FlowError(
            f"{where}: strict ティアでは require_peer_review = true を使えません（codeowners ゲートは同僚レビューを強制しないため）")
    if tier == "checked" and gate != "three-color":
        raise FlowError(f"{where}: checked ティアの gate は three-color でなければなりません（指定: gate={gate!r}）")
    if require_peer_review and (tier == "fast" or gate == "none"):
        # 検問（gate）が無いと同僚レビューを強制できない。強制できないのに require_peer_review = true と書ける状態を作らない
        raise FlowError(f"{where}: require_peer_review = true は、検問のある設定（tier = checked / strict かつ gate ≠ none）でだけ使えます"
                        f"（指定: tier={tier!r}, gate={gate!r}）")


def _build(
    entry: Mapping[str, Any], *, machine_tier: str, source: str, source_path: str | None, where: str = "設定",
) -> TachyConfig:
    tier = entry["tier"]
    peer = bool(entry.get("require_peer_review", False))
    if "auto_merge" in entry:
        auto_merge = entry["auto_merge"]
    elif tier == "checked":
        # checked の既定: 同僚レビューを要求するなら自動マージしない。会社機（機既定が checked）でも自動マージしない
        auto_merge = (not peer) and machine_tier != "checked"
    else:
        auto_merge = True
    gate = entry.get("gate") or _TIER_GATE[tier]
    auth_mode = entry.get("auth_mode") or _TIER_AUTH[tier]
    check_invariants(where, tier, gate, auth_mode, peer)
    ci_policy = entry.get("ci_policy", DEFAULT_CI_POLICY)
    _check_ci_policy(where, ci_policy, tier, auto_merge)
    return TachyConfig(
        tier=tier,
        base_branch=entry.get("base_branch"),
        auto_merge=auto_merge,
        require_peer_review=peer,
        gate=gate,
        auth_mode=auth_mode,
        app_config=entry.get("app_config"),
        app_pem=entry.get("app_pem"),
        token_path=entry.get("token_path"),
        source=source,
        source_path=source_path,
        branch_prefix=entry.get("branch_prefix"),
        app_profile=entry.get("app_profile"),
        ci_policy=ci_policy,
    )


def local_repos_path(env: Mapping[str, str] | None = None, home: Path | None = None) -> Path:
    env = os.environ if env is None else env
    home = Path.home() if home is None else home
    explicit = env.get("TACHY_REPOS_CONFIG")
    return Path(explicit).expanduser() if explicit else _under_home(LOCAL_REPOS_DEFAULT, home)


def _local_entry(path: Path, slugs: Sequence[str], *, explicit: bool) -> tuple[str, dict[str, Any]] | None:
    """repos.toml から、この repo のエントリ（キー, 内容）を返す。`<host>/<owner>/<repo>` が `<owner>/<repo>` に優先する。"""
    if _is_absent(path, "ローカル repo 設定"):
        if explicit:
            raise FlowError(f"TACHY_REPOS_CONFIG が指すファイルがありません: {path}")
        return None
    data = _read_toml(path, "ローカル repo 設定")
    unknown = sorted(set(data) - {"repos"})
    if unknown:
        raise FlowError(f"ローカル repo 設定（{path}）: 未知のトップレベルキー {', '.join(map(repr, unknown))}"
                        "（使えるのは [repos.\"…\"] だけ）")
    repos = data.get("repos", {})
    if not isinstance(repos, dict) or any(not isinstance(v, dict) for v in repos.values()):
        raise FlowError(f"ローカル repo 設定（{path}）: [repos.\"<owner>/<repo>\"] の表で書いてください")
    folded: dict[str, str] = {}
    for key in repos:
        if key.casefold() in folded:
            raise FlowError(f"ローカル repo 設定（{path}）: キー {folded[key.casefold()]!r} と {key!r} は大文字小文字を除くと同じです"
                            "（どちらが有効か曖昧なため拒否します）")
        folded[key.casefold()] = key
    for slug in slugs:
        key = folded.get(slug.casefold())
        if key is not None:
            return key, repos[key]
    return None


local_entry = _local_entry  # 他モジュール（pipeline の初回導入の承認）が読むための公開名


def config_from_text(text: str, *, where: str, machine_tier: str, layer: str = "repo") -> TachyConfig:
    """設定 1 件分の TOML 本文（base ブランチの .github/tachy.toml など）を検証して TachyConfig にする。"""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise FlowError(f"{where} の TOML が壊れています: {e}") from None
    entry = validate_entry(where, data, layer=layer)
    return _build(entry, machine_tier=machine_tier, source=layer, source_path=None, where=where)


def load_config(
    repo_root: Path | str | None,
    slugs: Sequence[str] = (),
    *,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> TachyConfig:
    """設定を 2 層＋既定の優先順で解決する。slugs は `<host>/<owner>/<repo>` と `<owner>/<repo>`（この順の優先）。"""
    env = os.environ if env is None else env
    home = Path.home() if home is None else home
    machine_tier, origin = resolve_machine_tier(env, home)

    if repo_root is not None:
        root = Path(repo_root)
        repo_file = root / REPO_CONFIG_REL
        ensure_no_symlink_path(root, repo_file)  # 不在判定より先に。親（.github）が symlink（ダングリング含む）でも「不在」扱いにしない
        try:
            st = os.lstat(repo_file)
        except FileNotFoundError:
            st = None
        except OSError as e:
            raise FlowError(f"repo 設定（{repo_file}）を調べられません: {e}") from None
        if st is not None:
            if not stat.S_ISREG(st.st_mode):
                raise FlowError(f"repo 設定（{repo_file}）が通常のファイルではありません（ディレクトリ・FIFO・symlink など）")
            where = f"repo 設定（{repo_file}）"
            entry = validate_entry(where, _read_toml(repo_file, "repo 設定"), layer="repo")
            return _build(entry, machine_tier=machine_tier, source="repo", source_path=str(repo_file), where=where)

    path = local_repos_path(env, home)
    found = _local_entry(path, slugs, explicit=bool(env.get("TACHY_REPOS_CONFIG")))
    if found is not None:
        key, raw = found
        where = f"ローカル repo 設定（{path} の [repos.\"{key}\"]）"
        entry = validate_entry(where, raw, layer="local")
        return _build(entry, machine_tier=machine_tier, source="local", source_path=f"{path}#{key}", where=where)

    return _build({"tier": machine_tier}, machine_tier=machine_tier, source="default", source_path=origin)
