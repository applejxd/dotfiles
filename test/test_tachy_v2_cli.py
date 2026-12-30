"""tachy v2（tachy_cli.py ＋ tachy/ パッケージ）の CLI 単体試験。全 OS 共通（非 Windows でも skip しない）。

ネットワークは偽の forge、git は一時 repo（push・fetch だけ偽物）、3 色検問は merge_gate.py の代役を差し込む。
実 forge・実 gitleaks は使わない。
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import sys
import urllib.parse
from itertools import product
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "home" / "dot_agents" / "skills" / "ai-pr-pipeline" / "scripts"
sys.path.insert(0, str(SCRIPTS))
from tachy import auth as tauth  # noqa: E402
from tachy import cli, onboard, pipeline  # noqa: E402
from tachy import config as tc  # noqa: E402
from tachy import forge as tforge  # noqa: E402
from tachy import gate as tgate  # noqa: E402
from tachy.common import EXIT_CI_FAILED, FlowError, run_git  # noqa: E402
from tachy.context import Context  # noqa: E402
from tachy.forge import Api, ApiError, ForgeClient, GtApi, Target  # noqa: E402

CI_FILE = """\
name: CI
on:
  pull_request:
  push:
    branches: [main]
jobs:
  ci:
    name: ci
    runs-on: ubuntu-latest
    steps:
      - run: echo ok
"""
ROOT_PATH = "/repos/owner/repo"


# --- 環境の隔離 -------------------------------------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """実機の ~/.config・git のグローバル設定（hook など）を読み書きしない。"""
    home = tmp_path / "home"
    (home / ".config").mkdir(parents=True)
    gitconfig = home / "gitconfig"
    nohooks = home / "nohooks"
    nohooks.mkdir()
    gitconfig.write_text(
        f"[user]\n\tname = t\n\temail = t@example.com\n[core]\n\thooksPath = {nohooks.as_posix()}\n[commit]\n\tgpgsign = false\n"
        "[init]\n\tdefaultBranch = main\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GITEA_CLI_CONFIG_DIR", str(home / "gt"))
    for name in ("TACHY_DEFAULT_TIER", "TACHY_REPOS_CONFIG", "TACHY_CONFIG", "GITEA_URL", "GITEA_TOKEN", "GITEA_TOKEN_FILE",
                 "GITEA_CLI_USER", "GITEA_CLI_REPO", "PIB_SANDBOX", "PI_SANDBOX_ACTIVE", "MISE_STATE_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TACHY_STATE", str(tmp_path / "state"))
    return home


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()


def make_repo(tmp_path: Path, *, ci: bool = True, branch: str | None = "ai/x", python: bool = False,
              remote: str | None = "http://gitea.test/owner/repo.git") -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / ".gitignore").write_text(".tmp/\n", encoding="utf-8")
    (repo / "README.md").write_text("demo\n", encoding="utf-8")
    if ci:
        (repo / ".gitea" / "workflows").mkdir(parents=True)
        (repo / ".gitea" / "workflows" / "ci.yml").write_text(CI_FILE, encoding="utf-8")
    if python:
        (repo / "pyproject.toml").write_text("[project]\nname='demo'\nversion='0'\n", encoding="utf-8")
        (repo / "tests").mkdir()
        (repo / "tests" / "test_a.py").write_text("def test_a():\n    assert True\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "chore: init")
    if remote:
        git(repo, "remote", "add", "origin", remote)
    if branch:
        git(repo, "switch", "-q", "-c", branch)
        (repo / "feature.txt").write_text("x\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "feat: x", "-m", "本文")
    return repo


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


class FakeForge(Api):
    """Gitea の API を、台本ではなく状態で偽装する。書き込み（POST・PATCH・PUT・DELETE）は self.calls に残す。"""

    def __init__(self, sha: str = "a" * 40, *, default: str = "main", admin: bool = True, conclusion: str = "success",
                 mergeable: bool | None = True, protection: dict | None = None) -> None:
        super().__init__("http://gitea.test", "")
        self.sha, self.default, self.admin, self.conclusion, self.mergeable = sha, default, admin, conclusion, mergeable
        self.protection = protection
        self.calls: list[tuple[str, str, Any]] = []
        self.pr: dict[str, Any] | None = None
        self.prs_by_head: dict[str, dict[str, Any]] = {}
        self.listing: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self.workflows = {"ci.yml": CI_FILE}
        self.branch_shas: dict[str, str] = {}
        self.private: Any = True
        self.delete_branch_on_merge: bool | None = None
        self.visibility: str | None = None
        self.reviews: list[dict[str, Any]] = []
        self.runs_override: list[Any] | None = None
        self.run_page_size: int | None = None

    def writes(self) -> list[tuple[str, str, Any]]:
        return [c for c in self.calls if c[0] in ("POST", "PATCH", "PUT", "DELETE")]

    def merges(self) -> list[tuple[str, str, Any]]:
        return [c for c in self.calls if c[0] == "POST" and c[1].endswith("/merge")]

    def request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        self.calls.append((method, path, body))
        path = path.replace("/repos/alice/repo", ROOT_PATH)  # `init --create` で作った repo（alice/repo）も同じ偽物で扱う
        if method == "GET" and path == "/user":
            return 200, {"login": "alice"}
        if method == "POST" and path == "/user/repos":
            return 201, {"name": body["name"]}
        if method == "GET" and path == ROOT_PATH:
            info = {"default_branch": self.default, "private": self.private, "has_actions": True,
                    "permissions": {"admin": self.admin, "push": True}}
            if self.private is None:
                del info["private"]
            if self.visibility is not None:
                info["visibility"] = self.visibility
            if self.delete_branch_on_merge is not None:
                info["delete_branch_on_merge"] = self.delete_branch_on_merge
            return 200, info
        if method == "PATCH" and path == ROOT_PATH:
            return 200, {}
        if method == "POST" and path == f"{ROOT_PATH}/branches":
            if body["new_branch_name"] in self.branch_shas:
                return 409, {"message": "branch already exists"}
            self.branch_shas[body["new_branch_name"]] = self.branch_shas.get(body["old_branch_name"], "0" * 40)
            return 201, {}
        if method == "GET" and path.startswith(f"{ROOT_PATH}/branches/"):
            name = urllib.parse.unquote(path.split("/branches/", 1)[1])
            if name not in self.branch_shas:
                return 404, {"message": "no branch"}
            return 200, {"name": name, "commit": {"id": self.branch_shas[name]}}
        if method == "POST" and path == f"{ROOT_PATH}/pulls":
            self.pr = {"number": 7, "state": "open", "merged": False, "mergeable": self.mergeable, "draft": False,
                       "html_url": f"{self.base_url}/owner/repo/pull/7",
                       "title": body["title"], "body": body["body"], "head": {"sha": self.sha, "ref": body["head"]},
                       "base": {"ref": body["base"], "repo": {"full_name": "owner/repo"}}}
            return 201, self.pr
        if method == "GET" and path.startswith(f"{ROOT_PATH}/pulls/7/reviews"):
            page = int(urllib.parse.parse_qs(path.split("?", 1)[1]).get("page", ["1"])[0])
            return 200, self.reviews if page == 1 else []
        if method == "GET" and path.startswith(f"{ROOT_PATH}/pulls/") and path.count("/") == 5 and path.rsplit("/", 1)[-1].isdigit():
            return (200, self.pr) if self.pr else (404, {"message": "none"})
        if method == "GET" and path.startswith(f"{ROOT_PATH}/pulls/"):  # gitea の find_pr: pulls/<base>/<head>
            _, _, rest = path.partition(f"{ROOT_PATH}/pulls/")
            _, _, head_q = rest.partition("/")
            head = urllib.parse.unquote(head_q)
            found = self.prs_by_head.get(head) or (self.pr if self.pr and self.pr["head"]["ref"] == head else None)
            return (200, found) if found else (404, {"message": "no pr"})
        if method == "GET" and path.startswith(f"{ROOT_PATH}/pulls?"):  # prs_into
            q = urllib.parse.parse_qs(path.split("?", 1)[1])
            if q.get("page", ["1"])[0] != "1":
                return 200, []
            return 200, self.listing.get((q["state"][0], q["base"][0]), [])
        if method == "GET" and path.startswith(f"{ROOT_PATH}/actions/runs"):
            q = urllib.parse.parse_qs(path.split("?", 1)[1])
            page = int(q.get("page", ["1"])[0])
            runs = self.runs_override if self.runs_override is not None else [
                {"id": 1, "name": "CI", "event": "pull_request", "status": "completed", "conclusion": self.conclusion,
                 "head_sha": q["head_sha"][0]}]
            per = int(q.get("limit", ["100"])[0]) if self.run_page_size is None else self.run_page_size
            chunk = runs[(page - 1) * per: page * per]
            return 200, {"workflow_runs": chunk, "total_count": len(runs)}
        if method == "GET" and "/commits/" in path and path.endswith("/status"):
            return 200, {"state": "success", "statuses": [{"context": "ci", "status": "success"}]}
        if method == "POST" and path == f"{ROOT_PATH}/pulls/7/merge":
            if body.get("merge_when_checks_succeed"):
                return 201, {}
            if body.get("head_commit_id") != self.sha:
                return 409, {"message": "head mismatch"}
            assert self.pr is not None
            self.pr.update(merged=True, state="closed")
            return 200, {}
        if path.startswith(f"{ROOT_PATH}/branch_protections"):
            if method == "GET":
                return (200, self.protection) if self.protection else (404, {})
            self.protection = {**(body or {}), "enable_status_check": True} if method in ("POST", "PATCH") else self.protection
            return (201 if method == "POST" else 200), {}
        if method == "GET" and path.startswith(f"{ROOT_PATH}/contents/"):
            target = path.split("/contents/", 1)[1].split("?", 1)[0]
            if target in (".gitea/workflows", ".github/workflows"):
                if target != ".gitea/workflows" or not self.workflows:
                    return 404, {}
                return 200, [{"name": n, "type": "file"} for n in self.workflows]
            name = target.rsplit("/", 1)[-1]
            return 200, {"content": base64.b64encode(self.workflows[name].encode()).decode()}
        return 404, {"message": f"no route {method} {path}"}


class FakeAuth:
    name = "user"

    def __init__(self, api: Any) -> None:
        self.api = api

    def make_api(self, kind: str, base_url: str) -> Any:
        return self.api

    def git_env(self, api, target, git=run_git):
        return {}, []


class FakeMG:
    """merge_gate.py の代役。扉ごとに (終了コード, 結果) を返し、呼ばれた引数を記録する。pre-merge は PR JSON を実物の正規化器で読む。"""

    def __init__(self, pre_open=(0, None), pre_merge=(0, None)) -> None:
        self.results = {"pre-open": pre_open, "pre-merge": pre_merge}
        self.calls: list[dict[str, Any]] = []
        self.pr_state = None

    def run_door_check(self, **kw):
        self.calls.append(kw)
        if kw["door"] == "pre-merge":
            real = tgate.load_merge_gate()
            raw = (Path(kw["cwd"]) / kw["pr_json_path"]).read_text(encoding="utf-8")
            self.pr_state = real.normalize_pr_state(raw, expected_base_branch="main")
        code, payload = self.results[kw["door"]]
        return code, payload or {"verdict": {0: "green", 10: "yellow", 20: "red"}[code], "summary_ja": f"fake {kw['door']}"}


def make_config(tier: str = "fast", **over: Any) -> tc.TachyConfig:
    defaults = {"fast": ("none", "user"), "checked": ("three-color", "user"), "strict": ("codeowners", "github-app")}[tier]
    base = {"tier": tier, "base_branch": None, "auto_merge": True, "require_peer_review": False, "gate": defaults[0],
            "auth_mode": defaults[1], "app_config": None, "app_pem": None, "token_path": None, "source": "default", "source_path": None}
    return tc.TachyConfig(**{**base, **over})


class Env:
    """1 回の CLI 実行に要る道具一式。push・fetch だけ偽物の git、偽の forge・時計・検問を持つ。"""

    def __init__(self, repo: Path, forge: FakeForge, *, tier: str = "fast", mg: FakeMG | None = None,
                 kind: str = "gitea", **cfg_over: Any) -> None:
        self.repo, self.forge, self.mg, self.clock = repo, forge, mg, Clock()
        self.pushes: list[list[str]] = []
        self.remote_sha: str | None = None
        self.fetch_fails = False
        self.config = make_config(tier, **cfg_over)
        forge.branch_shas.setdefault("main", git(repo, "rev-parse", "main"))
        gate = tgate.ThreeColorGate(mg) if self.config.gate == "three-color" and mg else tgate.make_gate(self.config)
        if kind == "github":
            forge.base_url = "https://github.com"
        target = Target(forge.base_url, "owner", "repo", "origin", str(repo), kind)

        def fake_git(args, *, cwd=None, env=None):
            if args[:1] == ["push"]:
                self.pushes.append(list(args))
                return subprocess.CompletedProcess(args, 0, "", "")
            if args[:1] == ["fetch"]:
                m = re.search(r"refs/heads/([^:\s]+)", args[-1])
                branch = m.group(1) if m else ""
                sha = self.forge.branch_shas.get(branch)
                if self.fetch_fails or sha is None:
                    return subprocess.CompletedProcess(args, 128, "", f"fatal: couldn't find remote ref {branch}")
                (self.repo / ".git" / "FETCH_HEAD").write_text(f"{sha}\t\tbranch '{branch}' of {args[-2]}\n", encoding="utf-8")
                tracking = args[-1].split(":", 1)[1]  # 実際の fetch と同じく、追跡ブランチも最新にする
                upd = run_git(["update-ref", tracking, sha], cwd=cwd)
                return subprocess.CompletedProcess(args, upd.returncode, "", upd.stderr)
            if args[:1] == ["ls-remote"]:
                if self.remote_sha is None:
                    return subprocess.CompletedProcess(args, 0, "", "")
                return subprocess.CompletedProcess(args, 0, f"{self.remote_sha}\t{args[-1]}\n", "")
            return run_git(args, cwd=cwd, env=env)

        self.ctx = Context(kind, target, forge, ForgeClient(kind, forge, "owner", "repo"), self.config, FakeAuth(forge), gate,
                           repo, fake_git, self.clock.sleep, self.clock.now)

    def factory(self, args, *, connect=True, create=False):
        if not connect:
            self.ctx.api, self.ctx.fc = None, None
        return self.ctx

    def run(self, *argv: str) -> int:
        return cli.main(["--cwd", str(self.repo), *argv], context_factory=self.factory)


def head_sha(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD")


# --- パーサ -----------------------------------------------------------------------------------------------------------

def all_parsers(parser: argparse.ArgumentParser):
    yield parser
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for sub in action.choices.values():
                yield from all_parsers(sub)


def test_parser_has_exactly_the_seven_verbs_and_disables_abbreviation_everywhere():
    parser = cli.build_parser()
    verbs = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices
    assert set(verbs) == {"init", "pr", "bundle", "check", "doctor", "status", "cleanup"}
    parsers = list(all_parsers(parser))
    assert len(parsers) >= 9
    assert all(p.allow_abbrev is False for p in parsers)


@pytest.mark.parametrize("old", ["finish", "submit", "start", "promote", "bootstrap", "issues", "ship-tree", "list", "check-auth",
                                 "protect", "create", "fini", "stat", "doc"])
def test_removed_and_abbreviated_verbs_are_rejected(old, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main([old])
    assert e.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["pr", "--dry"], ["pr", "--no-auto"], ["init", "--emit"], ["cleanup", "--work"],
                                  ["doctor", "--js"], ["pr", "--js"], ["--rep", "o/r", "status"], ["pr", "--no-automerge"]])
def test_option_abbreviation_is_rejected(argv, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert "unrecognized arguments" in err or "invalid choice" in err


def test_bundle_requires_land_and_init_modes_are_exclusive(capsys):
    for argv in (["bundle"], ["init", "--emit-only", "--apply"], ["init", "--tier", "ultra"], ["check", "bogus"]):
        with pytest.raises(SystemExit) as e:
            cli.main(argv)
        assert e.value.code == 2


def test_common_options_are_accepted_before_and_after_the_verb():
    p = cli.build_parser()
    a = p.parse_args(["--repo", "o/r", "--forge", "gitea", "status"])
    b = p.parse_args(["status", "--repo", "o/r", "--forge", "gitea"])
    assert (a.repo, a.forge) == (b.repo, b.forge) == ("o/r", "gitea")
    assert p.parse_args(["status"]).remote == "origin"
    assert p.parse_args(["bundle", "land", "x", "--repo", "o/r"]).repo == "o/r"


# --- fast: pr ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("tier", ["fast", "checked"])
def test_pr_json_is_one_document_and_keeps_progress_on_stderr(tmp_path, capsys, tier):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    env = Env(repo, forge, tier=tier, mg=FakeMG())
    assert env.run("pr", "--json", "--mode", "client") == 0
    cap = capsys.readouterr()
    result = json.loads(cap.out)
    assert result["schema_version"] == 1 and result["command"] == "pr" and result["platform"] == "gitea"
    assert result["status"] == "merged" and result["head_sha"] == head_sha(repo) and result["preflight"]["ok"] is True
    assert "マージ完了" in cap.err


def test_pr_json_forbid_repos_stops_before_any_remote_access(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)))
    monkeypatch.setenv("TACHY_FORBID_REPOS", " other/repo , OwNeR/RePo ")
    assert env.run("pr", "--json", "--fix") == 1
    result = json.loads(capsys.readouterr().out)
    assert (result["status"], result["reason_code"], result["next_actor"], result["next_action"]) == (
        "blocked", "WORK_PROFILE_FORBIDDEN", "human", "stop")
    assert not env.forge.calls and not env.pushes
    # 実際の Context 生成では Gitea トークン未設定でも禁止理由を先に返す。
    assert cli.main(["pr", "--cwd", str(repo), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["reason_code"] == "WORK_PROFILE_FORBIDDEN"


def test_pr_json_base_behind_stops_before_fix_and_server_writes(tmp_path, capsys):
    repo = make_repo(tmp_path, ci=False)
    original_sha = head_sha(repo)
    git(repo, "switch", "-q", "main")
    git(repo, "commit", "--allow-empty", "-qm", "advance base")
    git(repo, "switch", "-q", "ai/x")
    env = Env(repo, FakeForge(original_sha))
    assert env.run("pr", "--json", "--mode", "client", "--fix") == 1
    result = json.loads(capsys.readouterr().out)
    assert (result["status"], result["reason_code"], result["next_action"]) == ("blocked", "BASE_BEHIND", "update-base")
    assert head_sha(repo) == original_sha and not env.pushes
    assert not any(method != "GET" for method, _, _ in env.forge.calls)


def test_pr_json_flow_error_redacts_secrets_and_is_opt_in(tmp_path, capsys):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)))
    secret = "example-sensitive-string"
    env.ctx.auth.known_secrets = [secret]

    def fail(*_):
        raise FlowError(f"test auth: {secret}", code="AUTH_UNAVAILABLE")

    env.ctx.fc.repo_info = fail
    assert env.run("pr", "--json") == 1
    cap = capsys.readouterr()
    result = json.loads(cap.out)
    assert result["status"] == "error" and result["reason_code"] == "AUTH_UNAVAILABLE"
    assert "test auth" in result["message"] and secret not in cap.out + cap.err
    assert env.run("pr") == 1
    cap = capsys.readouterr()
    assert not cap.out and "test auth" in cap.err and secret not in cap.err


def test_fast_pr_client_lands_with_pinned_head(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    env = Env(repo, forge)
    assert env.run("pr", "--mode", "client", "--interval", "1") == 0
    out = capsys.readouterr().out
    assert "PR 作成: #7" in out and "マージ完了: #7" in out
    assert env.pushes and env.pushes[0] == [
        "push", "--no-recurse-submodules", "--no-follow-tags", "--set-upstream", "--", "origin", f"{forge.sha}:refs/heads/ai/x"]
    (merge,) = forge.merges()
    assert merge[2] == {"Do": "squash", "head_commit_id": forge.sha, "delete_branch_after_merge": True}
    assert forge.pr and forge.pr["title"] == "feat: x" and forge.pr["body"] == "本文" and forge.pr["base"]["ref"] == "main"


def test_fast_pr_rejects_protected_branches_without_any_write(tmp_path, capsys):
    repo = make_repo(tmp_path, branch=None)
    env = Env(repo, FakeForge(head_sha(repo)))
    assert env.run("pr", "--mode", "client") == 1  # main の上（base と同じ）
    assert "base 'main' と同じ" in capsys.readouterr().err
    git(repo, "switch", "-q", "-c", "develop")
    assert env.run("pr", "--mode", "client") == 1
    assert "保護枝" in capsys.readouterr().err
    assert env.forge.writes() == [] and env.pushes == []


def test_fast_pr_ci_failure_exits_4_and_does_not_merge(tmp_path, capsys):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo), conclusion="failure"))
    assert env.run("pr", "--mode", "client") == 4
    assert "CI 失敗" in capsys.readouterr().out
    assert env.forge.merges() == []


def test_fast_pr_without_ci_stops_before_push_and_fix_adds_minimal_ci(tmp_path, capsys):
    repo = make_repo(tmp_path, ci=False, python=True)
    forge = FakeForge("0" * 40)
    env = Env(repo, forge)
    assert env.run("pr", "--mode", "client") == 5
    assert env.pushes == [] and forge.writes() == []
    assert "最小 CI を足せます" in capsys.readouterr().out
    # --fix: CI を 1 コミット足してから、同じ PR で着地する
    before = git(repo, "rev-list", "--count", "HEAD")
    env2 = Env(repo, FakeForge("0" * 40))
    orig_request = env2.forge.request

    def request(method, path, body=None):
        if method == "POST" and path == f"{ROOT_PATH}/pulls":
            env2.forge.sha = head_sha(repo)  # PR の head は、CI コミット後の先頭
        return orig_request(method, path, body)

    env2.forge.request = request  # type: ignore[method-assign]
    assert env2.run("pr", "--mode", "client", "--fix") == 0
    assert int(git(repo, "rev-list", "--count", "HEAD")) == int(before) + 1
    assert git(repo, "log", "-1", "--format=%s").startswith("ci: 最小 CI を追加")
    assert (repo / ".gitea" / "workflows" / "ci.yml").is_file()
    assert "最小 CI を追加" in capsys.readouterr().out


def test_fast_pr_dry_run_writes_nothing(tmp_path, capsys):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)))
    assert env.run("pr", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "(dry-run)" in out and "tier=fast gate=none" in out
    assert env.forge.writes() == [] and env.pushes == []


def test_fast_pr_dry_run_on_bundle_does_not_create_the_branch(tmp_path):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)))
    assert env.run("pr", "--base", "bundle/x", "--dry-run") == 0
    assert env.forge.writes() == []


def test_fast_pr_auto_merge_false_creates_pr_only(tmp_path, capsys):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)), auto_merge=False)
    assert env.run("pr") == 0
    assert "自動マージは予約しません" in capsys.readouterr().out
    assert env.pushes and env.forge.merges() == []
    env2 = Env(repo, FakeForge(head_sha(repo)))
    assert env2.run("pr", "--no-auto-merge") == 0 and env2.forge.merges() == []


def test_fast_pr_server_mode_falls_back_to_client_without_admin(tmp_path, capsys):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo), admin=False))
    assert env.run("pr") == 0
    assert "使えないため、CI の完了を待ってからマージします" in capsys.readouterr().out
    assert env.forge.merges()[0][2]["Do"] == "squash"
    env2 = Env(repo, FakeForge(head_sha(repo), admin=False))
    assert env2.run("pr", "--mode", "server") == 1


def test_fast_pr_server_mode_reserves_auto_merge_with_existing_protection(tmp_path, capsys):
    repo = make_repo(tmp_path)
    protection = {"enable_status_check": True, "status_check_contexts": ["CI / ci (pull_request)"]}
    forge = FakeForge(head_sha(repo), protection=protection)
    env = Env(repo, forge)
    assert env.run("pr", "--mode", "server") == 0
    assert "自動マージ: scheduled" in capsys.readouterr().out
    (merge,) = forge.merges()
    assert merge[2]["merge_when_checks_succeed"] is True


@pytest.mark.parametrize("merged_head", ["pushed", "different", "missing"])
def test_fast_pr_server_wait_checks_merged_gitea_pull_ref_sha(tmp_path, monkeypatch, capsys, merged_head):
    repo = make_repo(tmp_path)
    pushed = head_sha(repo)
    protection = {"enable_status_check": True, "status_check_contexts": ["CI / ci (pull_request)"]}
    forge = FakeForge(pushed, protection=protection)
    env = Env(repo, forge)

    def merge_and_delete_branch(seconds):
        (reservation,) = forge.merges()
        assert reservation[2]["merge_when_checks_succeed"] is True
        assert reservation[2]["delete_branch_after_merge"] is True
        assert forge.pr is not None and forge.pr["state"] == "open"
        assert forge.pr["head"]["ref"] == "ai/x"
        head = {"ref": "refs/pull/7/head"}
        if merged_head != "missing":
            head["sha"] = pushed if merged_head == "pushed" else git(repo, "rev-parse", "main")
        forge.pr.update(merged=True, state="closed", head=head)
        env.clock.sleep(seconds)

    monkeypatch.setattr(env.ctx, "sleep", merge_and_delete_branch)
    assert env.run("pr", "--mode", "server", "--wait", "10") == (0 if merged_head == "pushed" else 1)
    assert len(env.pushes) == 1 and f"{pushed}:refs/heads/ai/x" in env.pushes[0]
    out = capsys.readouterr()
    assert "待機中: #7" in out.out
    if merged_head == "pushed":
        assert "マージ完了: #7" in out.out
    else:
        assert "マージ完了" not in out.out
        assert "push した先端" in out.err


def test_pr_json_server_wait_records_closed_without_merge(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path)
    protection = {"enable_status_check": True, "status_check_contexts": ["CI / ci (pull_request)"]}
    forge = FakeForge(head_sha(repo), protection=protection)
    env = Env(repo, forge)

    def close_pr(seconds):
        assert forge.pr is not None and forge.pr["state"] == "open"
        forge.pr.update(state="closed", merged=False)
        env.clock.sleep(seconds)

    monkeypatch.setattr(env.ctx, "sleep", close_pr)
    assert env.run("pr", "--json", "--mode", "server", "--wait", "10") == EXIT_CI_FAILED
    result = json.loads(capsys.readouterr().out)
    assert (result["status"], result["reason_code"], result["merged"]) == ("closed", "PR_CLOSED", False)


def test_fast_pr_github_forces_client_and_rejects_server_mode(tmp_path):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)))
    env.ctx.kind = "github"
    assert env.run("pr", "--mode", "server") == 1


# --- fast: bundle -----------------------------------------------------------------------------------------------------

def test_bundle_child_pr_creates_the_bundle_and_lands_into_it(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    env = Env(repo, forge)
    assert env.run("pr", "--base", "bundle/x") == 0
    out = capsys.readouterr().out
    assert "bundle 'bundle/x' を 'main' の先端から作成しました" in out
    assert ("POST", f"{ROOT_PATH}/branches", {"new_branch_name": "bundle/x", "old_branch_name": "main"}) in forge.calls
    assert forge.pr and forge.pr["base"]["ref"] == "bundle/x"
    assert len(forge.merges()) == 1
    assert env.run("pr", "--base", "bundle/x", "--mode", "server") == 1


def test_bundle_land_aggregates_closes_and_lands_to_default_branch(tmp_path, capsys):
    repo = make_repo(tmp_path, branch=None)
    forge = FakeForge("b" * 40)
    forge.listing[("closed", "bundle/x")] = [
        {"number": 3, "title": "feat: a", "body": "Closes #4", "merged": True, "merged_at": "t", "base": {"ref": "bundle/x"}},
        {"number": 5, "title": "feat: b", "body": "", "merged": True, "merged_at": "t", "base": {"ref": "bundle/x"}}]
    env = Env(repo, forge)
    assert env.run("bundle", "land", "x", "--dry-run") == 0
    assert "feat: a ほか 1 件（bundle/x）" in capsys.readouterr().out and forge.writes() == []
    assert env.run("bundle", "land", "x") == 0
    assert forge.pr and forge.pr["head"]["ref"] == "bundle/x" and forge.pr["base"]["ref"] == "main"
    assert "Closes #4" in forge.pr["body"]
    assert len(forge.merges()) == 1 and env.pushes == []


@pytest.mark.parametrize("key, value, reason", [
    ("TACHY_FORBID_REPOS", " other/repo , OwNeR/RePo ", "PR 提出は禁止"),
    ("PIB_SANDBOX", "offline", "オフラインの sandbox"),
])
def test_bundle_land_preflight_rejects_before_updating_existing_pr(tmp_path, capsys, monkeypatch, key, value, reason):
    repo = make_repo(tmp_path, branch=None)
    forge = FakeForge("b" * 40)
    forge.pr = pr_dict(state="open", head={"ref": "bundle/x", "sha": forge.sha})
    forge.listing[("closed", "bundle/x")] = [
        {"number": 3, "title": "feat: a", "body": "Closes #4", "merged": True, "base": {"ref": "bundle/x"}},
    ]
    env = Env(repo, forge)
    monkeypatch.setenv(key, value)
    assert env.run("bundle", "land", "x") == 1
    assert not forge.calls and not env.pushes
    assert reason in capsys.readouterr().err
    # 実際の Context 生成でも認証より先に拒否理由を返す。
    assert cli.main(["--cwd", str(repo), "bundle", "land", "x"]) == 1
    assert reason in capsys.readouterr().err


def test_bundle_land_without_merged_children_fails(tmp_path, capsys):
    repo = make_repo(tmp_path, branch=None)
    env = Env(repo, FakeForge("b" * 40))
    assert env.run("bundle", "land", "x") == 1
    assert "取り込み済みの PR がありません" in capsys.readouterr().err


def test_bundle_land_is_refused_for_gated_tiers(tmp_path, capsys):
    repo = make_repo(tmp_path, branch=None)
    env = Env(repo, FakeForge("b" * 40), tier="checked", mg=FakeMG())
    assert env.run("bundle", "land", "x") == 1
    assert "集約検問を未実装" in capsys.readouterr().err
    assert env.forge.writes() == []


# --- checked: 3 色検問 ------------------------------------------------------------------------------------------------

def reds(summary: str = "秘密の疑い"):
    return 20, {"verdict": "red", "red_reasons": ["SECRET_LEAK"], "yellow_reasons": [], "summary_ja": summary}


def yellows():
    return 10, {"verdict": "yellow", "red_reasons": [], "yellow_reasons": ["GOALPOST_TOUCHED"], "summary_ja": "人の確認が要る"}


def test_checked_pre_open_red_stops_before_push_and_pr(tmp_path, capsys):
    repo = make_repo(tmp_path)
    mg = FakeMG(pre_open=reds())
    env = Env(repo, FakeForge(head_sha(repo)), tier="checked", mg=mg)
    assert env.run("pr") == 20
    out = capsys.readouterr().out
    assert "🔴 RED" in out and "SECRET_LEAK" in out and "停止します" in out
    assert env.pushes == [] and env.forge.writes() == []
    (call,) = mg.calls
    assert call["door"] == "pre-open" and call["base_ref"] == "refs/remotes/origin/main" and call["expected_head_sha"] == head_sha(repo)


def test_checked_pre_open_yellow_stops_with_reason_and_open_on_yellow_stops_after_pr(tmp_path, capsys):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)), tier="checked", mg=FakeMG(pre_open=yellows()))
    assert env.run("pr") == 10
    out = capsys.readouterr().out
    assert "🟡 YELLOW" in out and "GOALPOST_TOUCHED" in out and "--open-on-yellow" in out
    assert env.pushes == [] and env.forge.writes() == []
    env2 = Env(repo, FakeForge(head_sha(repo)), tier="checked", mg=FakeMG(pre_open=yellows()))
    assert env2.run("pr", "--open-on-yellow") == 10
    out2 = capsys.readouterr().out
    assert "PR 作成: #7" in out2 and "マージはしません" in out2
    assert env2.pushes and env2.forge.pr is not None and env2.forge.merges() == []
    assert [c["door"] for c in env2.mg.calls] == ["pre-open"]  # pre-merge には進まない


def test_checked_green_runs_pre_merge_then_merges_pinned(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    mg = FakeMG()
    env = Env(repo, forge, tier="checked", mg=mg)
    assert env.run("pr") == 0
    assert [c["door"] for c in mg.calls] == ["pre-open", "pre-merge"]
    pm = mg.calls[1]
    assert pm["expected_head_sha"] == forge.sha and pm["pr_json_path"] == ".tmp/tachy/pr-7.json"
    # PR JSON は実物の normalize_pr_state が「緑・マージ可能」と読める形
    st = mg.pr_state
    assert st.ok and st.state == "ready_ci_green" and st.pr_head_sha == forge.sha and not st.base_conflict_or_behind
    assert "マージ完了: #7" in capsys.readouterr().out
    (merge,) = forge.merges()
    assert merge[2]["head_commit_id"] == forge.sha
    assert env.pushes  # PR 作成前に push 済み


@pytest.mark.parametrize(("result", "code"), [(reds(), 20), (yellows(), 10)])
def test_checked_pre_merge_non_green_does_not_merge(tmp_path, capsys, result, code):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)), tier="checked", mg=FakeMG(pre_merge=result))
    assert env.run("pr") == code
    out = capsys.readouterr().out
    assert "自動マージしません" in out
    assert env.forge.merges() == [] and env.forge.pr is not None and env.forge.pr["merged"] is False


def test_checked_auto_merge_false_reports_and_skips_merge(tmp_path, capsys):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)), tier="checked", mg=FakeMG(), auto_merge=False)
    assert env.run("pr") == 0
    out = capsys.readouterr().out
    assert "auto_merge=false のため自動マージを省略" in out and "🟢 GREEN" in out
    assert env.forge.merges() == [] and env.forge.pr is not None


@pytest.mark.parametrize(
    ("policy", "ci", "auto_merge", "flags", "expected", "waits"),
    [
        ("auto", False, False, (), 0, False),
        ("auto", False, True, ("--no-auto-merge",), 0, False),
        ("auto", True, False, (), 0, True),
        ("disabled", True, False, (), 0, False),
        ("required", False, False, (), 5, False),
        ("auto", False, True, (), 5, False),
        ("auto", False, False, ("--fix",), 0, True),
    ],
)
def test_checked_ci_routing(tmp_path, monkeypatch, capsys, policy, ci, auto_merge, flags, expected, waits):
    repo = make_repo(tmp_path, ci=ci)
    mg = FakeMG()
    env = Env(repo, FakeForge(head_sha(repo)), tier="checked", mg=mg, ci_policy=policy, auto_merge=auto_merge)
    if policy == "disabled":
        monkeypatch.setattr(pipeline, "ci_missing", lambda _: pytest.fail("disabled で CI を検査した"))
    if "--fix" in flags:
        # 検問・待機のルートだけ検査する。CI を書いてコミットする挙動は init / fix の既存試験で検証済み。
        fixes = []
        monkeypatch.setattr(pipeline, "apply_fix", lambda *args: fixes.append(args))
    assert env.run("pr", *flags, "--dry-run") == expected
    dry = capsys.readouterr().out
    assert env.pushes == [] and env.forge.writes() == []
    assert f"ci_policy={policy}" in dry
    if expected == 0:
        assert f"mode={'client' if waits else 'none'}" in dry
        assert f"CI 待機={'あり' if waits else '省略'}" in dry
    mg.calls.clear()
    assert env.run("pr", *flags) == expected
    out = capsys.readouterr().out
    if "--fix" in flags:
        assert len(fixes) == 1
    assert env.forge.merges() == []
    assert bool([p for _, p, _ in env.forge.calls if "/actions/runs" in p]) == waits
    assert [c["door"] for c in mg.calls] == (["pre-open", "pre-merge"] if waits else ["pre-open"] if expected == 0 else [])
    if expected == 5:
        assert env.pushes == [] and env.forge.writes() == []
        if policy == "required":
            assert 'ci_policy = "disabled"' in out
    else:
        assert len(env.pushes) == 1 and env.forge.pr is not None
        if not waits:
            assert f"PR 提出完了: #7 {env.forge.pr['html_url']} / 検問済み HEAD {head_sha(repo)}" in out
            assert "人間が確認" in out and "CI 待機は省略" in out
            if policy == "auto":
                assert 'ci_policy = "required"' in out


def test_ci_policy_rank_has_no_weakening_holes():
    # base → current の許容関係（据置を含む）を、実装の順位とは独立した表で全探索する。
    permits = {"disabled": {"disabled", "auto", "required"}, "auto": {"auto", "required"}, "required": {"required"}}
    for base, current in product(permits, repeat=2):
        old = make_config("checked", auto_merge=False, ci_policy=base)
        new = make_config("checked", auto_merge=False, ci_policy=current)
        expected = [] if current in permits[base] else [f"ci_policy が {base} から {current} に下がっています"]
        assert pipeline.weakening(new, old) == expected


def test_only_checked_manual_ci_can_use_the_new_skip_route():
    allowed = {("checked", False, "disabled", False), ("checked", False, "disabled", True),
               ("checked", False, "auto", True)}
    for expectation in product(("fast", "checked", "strict"), (True, False), ("auto", "required", "disabled"), (True, False)):
        tier, merge, policy, missing = expectation
        cfg = make_config(tier, auto_merge=merge, ci_policy=policy)
        assert pipeline._skip_checked_ci(cfg, merge=merge, ci_missing_in_worktree=missing) == (expectation in allowed)


def test_pre_open_peer_review_exception_is_exact():
    peer, other = "PEER_REVIEW_REQUIRED", "REVIEW_EVIDENCE_MISSING"
    reasons = [r for n in range(3) for r in product((peer, other), repeat=n)]
    permitted = {(10, (), (peer,))}
    for case in product((0, 10, 20), reasons, reasons):
        code, red, yellow = case
        result = tgate._result(code, {"red_reasons": red, "yellow_reasons": yellow})
        assert result.reasons == red + yellow
        assert result.yellow_only_peer_review == (case in permitted)


@pytest.mark.parametrize(
    ("ci", "merge", "yellow", "red", "flags", "opens", "waits", "expected"),
    [
        (False, False, ["PEER_REVIEW_REQUIRED"], [], (), True, False, 0),
        (True, False, ["PEER_REVIEW_REQUIRED"], [], (), True, True, 0),
        (True, True, ["PEER_REVIEW_REQUIRED"], [], (), True, False, 10),
        (False, False, ["PEER_REVIEW_REQUIRED", "PUBLIC_OR_UNKNOWN_VISIBILITY"], [], (), False, False, 10),
        (False, False, ["PEER_REVIEW_REQUIRED"], ["SECRET_LEAK"], (), False, False, 10),
        (False, False, ["PEER_REVIEW_REQUIRED", "REVIEW_EVIDENCE_MISSING"], [], ("--open-on-yellow",), True, False, 10),
    ],
)
def test_checked_peer_review_only_opens_pr(tmp_path, capsys, ci, merge, yellow, red, flags, opens, waits, expected):
    repo = make_repo(tmp_path, ci=ci)
    mg = FakeMG(pre_open=(10, {"yellow_reasons": yellow, "red_reasons": red}))
    env = Env(repo, FakeForge(head_sha(repo)), tier="checked", mg=mg, auto_merge=merge, require_peer_review=True)
    assert env.run("pr", *flags) == expected
    assert bool(env.pushes) == opens and bool(env.forge.pr) == opens
    assert env.forge.merges() == []
    assert [c["door"] for c in mg.calls] == (["pre-open", "pre-merge"] if waits else ["pre-open"])
    out = capsys.readouterr().out
    if opens and not waits and yellow == ["PEER_REVIEW_REQUIRED"]:
        assert "同僚の Approve" in out


def test_checked_ci_failure_never_reaches_pre_merge(tmp_path):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo), conclusion="failure"), tier="checked", mg=FakeMG())
    assert env.run("pr") == 4
    assert [c["door"] for c in env.mg.calls] == ["pre-open"]


def test_checked_rejects_server_mode_and_protected_head(tmp_path, capsys):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)), tier="checked", mg=FakeMG())
    assert env.run("pr", "--mode", "server") == 1
    assert "server" in capsys.readouterr().err
    git(repo, "switch", "-q", "-c", "develop")
    assert env.run("pr") == 1 and env.mg.calls == []


def test_checked_requires_head_to_match_current_branch(tmp_path):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)), tier="checked", mg=FakeMG())
    assert env.run("pr", "--head", "ai/other") == 1
    assert env.mg.calls == []


def test_checked_gate_exception_is_red_fail_closed(tmp_path):
    class Boom(FakeMG):
        def run_door_check(self, **kw):
            raise RuntimeError("boom")

    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)), tier="checked", mg=Boom())
    assert env.run("pr") == 20
    assert env.pushes == []


def test_checked_passes_peer_review_requirement_to_the_gate(tmp_path):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)), tier="checked", mg=FakeMG(), require_peer_review=True, auto_merge=True)
    assert env.run("pr") == 0
    assert all(c["require_peer_review"] is True for c in env.mg.calls)


def test_checked_dry_run_runs_pre_open_only(tmp_path):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)), tier="checked", mg=FakeMG())
    assert env.run("pr", "--dry-run") == 0
    assert [c["door"] for c in env.mg.calls] == ["pre-open"] and env.forge.writes() == [] and env.pushes == []


# --- check（merge_gate への透過）-------------------------------------------------------------------------------------

def test_check_forwards_arguments_and_returns_exit_code_transparently(monkeypatch, capsys):
    seen: list[list[str]] = []

    class FakeModule:
        @staticmethod
        def main(argv):
            seen.append(list(argv))
            return {"stamp-verify": 0, "record-review": 0, "pre-open": 10, "pre-merge": 20}[argv[0]]

    monkeypatch.setattr(cli, "load_merge_gate", lambda: FakeModule)
    assert cli.main(["check", "pre-open", "--cwd", "x", "--base-ref", "origin/main"]) == 10
    assert cli.main(["check", "pre-merge", "--pr-json", ".tmp/p.json"]) == 20
    assert cli.main(["check", "stamp-verify", "--command", "pytest"]) == 0
    assert cli.main(["--cwd", "/work", "check", "record-review", "--verdict", "approve", "--reviewed-commit", "abc"]) == 0
    assert seen[0] == ["pre-open", "--cwd", "x", "--base-ref", "origin/main"]
    assert seen[1] == ["pre-merge", "--pr-json", ".tmp/p.json"]
    assert seen[2] == ["stamp-verify", "--command", "pytest"]
    assert seen[3][:3] == ["record-review", "--cwd", "/work"]


def test_check_runs_the_real_merge_gate_without_modification(tmp_path, capsys):
    repo = make_repo(tmp_path, branch=None, remote=None)
    assert cli.main(["check", "stamp-verify", "--cwd", str(repo), "--command", "true"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["action"] == "stamp-verify" and payload["ok"] is True
    assert (repo / ".tmp" / "review" / "evidence.json").is_file()
    # pre-merge は --pr-json が無いと赤（fail-closed）。終了コード 20 をそのまま返す
    assert cli.main(["check", "pre-merge", "--cwd", str(repo)]) == 20
    assert json.loads(capsys.readouterr().out)["verdict"] == "red"


# --- status / cleanup / doctor ----------------------------------------------------------------------------------------

def test_status_reports_tier_and_pr(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    env = Env(repo, forge)
    assert env.run("status") == 0
    out = capsys.readouterr().out
    assert "tier=fast gate=none auto_merge=True" in out and "PR なし" in out
    forge.request("POST", f"{ROOT_PATH}/pulls", {"head": "ai/x", "base": "main", "title": "t", "body": ""})
    assert env.run("status") == 0
    out = capsys.readouterr().out
    assert "#7 ai/x -> main: open / ci=success" in out


@pytest.mark.parametrize("flag", ["--reruns-used", "--fix-rounds-used", "--base-updates-used"])
def test_status_rejects_negative_budget(flag):
    with pytest.raises(SystemExit) as exc:
        cli.main(["status", "--json", flag, "-1"])
    assert exc.value.code == 2


def test_status_json_checks_pinned_local_or_explicit_sha(tmp_path, capsys):
    repo = make_repo(tmp_path)
    tip = head_sha(repo)
    forge = FakeForge(tip)
    env = Env(repo, forge, tier="checked", mg=FakeMG(), require_peer_review=True)
    assert env.run("status", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert (data["command"], data["schema_version"], data["reason_code"]) == ("status", 1, "NO_PR")
    assert not data["approve_gate"]["ready"] and "head_sha" not in data
    forge.request("POST", f"{ROOT_PATH}/pulls", {"head": "ai/x", "base": "main", "title": "t", "body": ""})
    assert env.run("status", "--json", "--expect-sha", "e" * 40) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["reason_code"] == "PR_SHA_CHANGED" and not data["approve_gate"]["sha_match"]
    assert data["approve_gate"]["expected_sha_source"] == "explicit" and data["approve_gate"]["ready"] is False
    for flags, source, ready in (([], "local", False), (["--expect-sha", tip], "explicit", True)):
        assert env.run("status", "--json", *flags) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["reason_code"] == "AWAIT_APPROVAL" and data["expected_sha"] == tip
        gate = data["approve_gate"]
        assert gate["sha_match"] and gate["base_up_to_date"] and gate["required_ci"] == "green"
        assert gate["expected_sha_source"] == source and gate["ready"] is ready


def test_cleanup_json_keeps_text_lines_and_classifies_failures(tmp_path, capsys, monkeypatch):
    repo = make_repo(tmp_path)
    tip = head_sha(repo)
    git(repo, "branch", "ai/old")
    forge = FakeForge(tip)
    forge.prs_by_head["ai/old"] = pr_dict(state="closed", merged=True, head={"ref": "ai/old", "sha": tip})
    env = Env(repo, forge)
    assert env.run("cleanup", "--dry-run") == 0
    text = capsys.readouterr().out
    assert env.run("cleanup", "--json", "--dry-run") == 0
    data = json.loads(capsys.readouterr().out)
    assert (data["command"], data["status"], data["reason_code"]) == ("cleanup", "deferred", "CLEANUP_DEFERRED")
    assert "".join(e["line"] + "\n" for e in data["events"]) == text
    assert [(e["branch"], e["reason_code"]) for e in data["events"]] == [("ai/x", "NO_PR"), ("ai/old", "DRY_RUN")]

    original = env.ctx.git

    def fail_delete(args, **kwargs):
        if args[:3] == ["branch", "-D", "--"]:
            return subprocess.CompletedProcess(args, 1, "", "cannot delete")
        return original(args, **kwargs)

    monkeypatch.setattr(env.ctx, "git", fail_delete)
    assert env.run("cleanup", "--json") == 1
    data = json.loads(capsys.readouterr().out)
    assert (data["status"], data["reason_code"], data["next_action"]) == ("error", "CLEANUP_ERROR", "stop")
    assert data["events"][-1] == {"branch": "ai/old", "outcome": "error", "reason_code": "BRANCH_DELETE_FAILED", "path": None,
                                  "line": "[cleanup] 残す: ai/old（削除に失敗: cannot delete）"}
    assert env.run("cleanup") == 0
    assert capsys.readouterr().out.endswith(data["events"][-1]["line"] + "\n")


def test_cleanup_dry_run_keeps_unmerged_and_lists_merged(tmp_path, capsys):
    repo = make_repo(tmp_path)
    git(repo, "branch", "ai/old", "main")
    tip = git(repo, "rev-parse", "ai/old")
    forge = FakeForge(head_sha(repo))
    forge.prs_by_head["ai/old"] = {"number": 3, "state": "closed", "merged": True, "head": {"sha": tip, "ref": "ai/old"},
                                    "base": {"ref": "main", "repo": {"full_name": "owner/repo"}}}
    env = Env(repo, forge)
    assert env.run("cleanup", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "(dry-run) ブランチを削除: ai/old" in out and "残す: ai/x（PR なし）" in out
    assert git(repo, "branch", "--list", "ai/old")  # dry-run なので消えていない
    assert env.run("cleanup") == 0
    assert git(repo, "branch", "--list", "ai/old") == ""


@pytest.mark.parametrize("sha_matches", [True, False], ids=["same-tip", "different-tip"])
def test_gitea_status_and_cleanup_with_deleted_pr_branch(tmp_path, capsys, sha_matches):
    repo = make_repo(tmp_path)
    git(repo, "branch", "ai/old")
    tip = git(repo, "rev-parse", "ai/old")
    merged_sha = tip if sha_matches else git(repo, "rev-parse", "main")
    forge = FakeForge(tip)
    # forge は旧ブランチ名で検索しても、マージ済み PR の head.ref に PR 専用 ref を返す。
    forge.pr = forge.prs_by_head["ai/old"] = pr_dict(
        state="closed", merged=True, head={"ref": "refs/pull/7/head", "sha": merged_sha})
    env = Env(repo, forge)
    assert env.run("status", "--head", "ai/old") == 0
    assert "#7 ai/old -> main: merged / ci=success" in capsys.readouterr().out

    assert env.run("cleanup") == 0
    out = capsys.readouterr().out
    if sha_matches:
        assert "ブランチを削除: ai/old" in out
        assert git(repo, "branch", "--list", "ai/old") == ""
    else:
        assert "残す: ai/old（PR の head と手元の先頭が違う" in out
        assert git(repo, "rev-parse", "ai/old") == tip


def test_gitea_status_and_cleanup_keep_closed_unmerged_branch_with_deleted_remote(tmp_path, capsys):
    repo = make_repo(tmp_path)
    tip = head_sha(repo)
    git(repo, "branch", "ai/merged")
    forge = FakeForge(tip)
    forge.pr = forge.prs_by_head["ai/x"] = pr_dict(state="closed", merged=False, head={"ref": "refs/pull/7/head", "sha": tip})
    forge.prs_by_head["ai/merged"] = pr_dict(number=8, state="closed", merged=True, head={"ref": "refs/pull/8/head", "sha": tip})
    env = Env(repo, forge)
    assert env.run("status") == 0
    assert "#7 ai/x -> main: closed" in capsys.readouterr().out
    assert env.run("cleanup") == 0
    out = capsys.readouterr().out
    assert "残す: ai/x（PR は未マージ）" in out
    assert "ブランチを削除: ai/merged" in out
    assert git(repo, "rev-parse", "ai/x") == tip
    assert git(repo, "branch", "--list", "ai/merged") == ""


def test_doctor_prints_structured_tier_source_gate_ci_and_protection(tmp_path, capsys):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)))
    assert env.run("doctor") == 0
    out = capsys.readouterr().out
    for needle in ("ティア: fast / 設定元: default", "ゲート: none / 認証: user / 自動マージ: True",
                   "接続 OK: http://gitea.test（gitea）/ ユーザー=alice", "default_branch=main admin=True", "保護: main = none",
                   "CI（作業ツリー）: あり"):
        assert needle in out, needle
    env2 = Env(repo, FakeForge(head_sha(repo)), tier="checked", mg=FakeMG(), source="repo", source_path="/x/.github/tachy.toml")
    assert env2.run("doctor", "--json") == 0
    report = json.loads(capsys.readouterr().out)
    assert report["tier"] == "checked" and report["gate"] == "three-color" and report["source"] == "repo"
    assert report["source_path"] == "/x/.github/tachy.toml" and report["ci_in_worktree"] is True and report["problems"] == []
    assert report["protection"]["state"] == "none" and report["user"] == "alice"


@pytest.mark.parametrize(("setting", "admin"), [(False, True), (False, False), (True, True), (None, True)])
def test_github_delete_branch_hint_is_advisory_in_pr_and_doctor(tmp_path, capsys, setting, admin):
    repo = make_repo(tmp_path, ci=False, remote="https://github.com/owner/repo.git")
    forge = FakeForge(head_sha(repo), admin=admin)
    forge.delete_branch_on_merge = setting
    env = Env(repo, forge, kind="github", tier="checked", mg=FakeMG(), auto_merge=False)
    assert env.run("pr") == 0
    pr_out = capsys.readouterr().out
    assert [p for _, p, _ in forge.writes()] == [f"{ROOT_PATH}/pulls"]
    assert env.run("doctor") == 0
    doctor_out = capsys.readouterr().out
    assert "ci_policy=auto" in doctor_out
    assert env.run("doctor", "--json") == 0
    report = json.loads(capsys.readouterr().out)
    assert report["delete_branch_on_merge"] is setting and report["ci_policy"] == "auto"
    assert report["problems"] == []
    assert [p for _, p, _ in forge.writes()] == [f"{ROOT_PATH}/pulls"]
    for out in (pr_out, doctor_out, "\n".join(report["hints"])):
        assert ("https://github.com/owner/repo/settings" in out) == (setting is False)
        command = "gh api -X PATCH repos/owner/repo -F delete_branch_on_merge=true --hostname github.com"
        assert (command in out) == (setting is False and admin)


def test_doctor_reports_missing_ci(tmp_path, capsys):
    repo = make_repo(tmp_path, ci=False)
    env = Env(repo, FakeForge(head_sha(repo)))
    assert env.run("doctor") == 0
    assert "CI（作業ツリー）: なし" in capsys.readouterr().out


# --- Gitea の認証と診断 -----------------------------------------------------------------------------------------------

GT_URL = "http://gitea.test"
AUTH_FIXTURE = "fixture-only-secret"


def gt_output(*, status=None, data=None, error=None, code=0):
    headers = f"HTTP/1.1 {status} fixture\r\nContent-Type: application/json\r\n\r\n" if status is not None else ""
    stderr = headers + (json.dumps({"error": error}) if error is not None else "")
    return subprocess.CompletedProcess([], code, json.dumps(data) if data is not None else "", stderr)


@pytest.mark.parametrize("status,body", [(200, {"name": "fixture"}), (204, None), (404, {"message": "missing"}),
                                        (401, {"message": "rejected"}), (403, {"message": "forbidden"})])
def test_gt_api_reads_headers_from_stderr_and_body_from_stdout(status, body):
    error = {"status": status, "message": "CLI diagnostic"} if status >= 400 else None
    api = GtApi(GT_URL, run=lambda *a, **kw: gt_output(status=status, data=body, error=error, code=int(bool(error))))
    assert api.request("GET", "/user") == (status, body)
    if error:
        with pytest.raises(ApiError) as exc:
            api.call("GET", "/user")
        assert (exc.value.kind, exc.value.status) == ("http", status)


def test_gt_api_reads_http_status_after_warning_lines():
    proc = gt_output(status=200, data={"login": "bot"}, error={"status": 403, "message": "ignored"})
    proc.stderr = "warning: fixture\r\n\r\n" + proc.stderr
    assert GtApi(GT_URL, run=lambda *a, **kw: proc).request("GET", "/user") == (200, {"login": "bot"})


@pytest.mark.parametrize("error,code,kind", [({"kind": "authentication", "message": AUTH_FIXTURE}, 4, "auth"),
                                             ({"code": 4}, 1, "auth"),
                                             ({"kind": "failure", "message": "cannot reach: connection refused"}, 1, "connection"),
                                             ({"kind": "usage", "message": "unknown command"}, 2, "cli")])
def test_gt_api_classifies_headerless_error_without_echoing_cli_output(error, code, kind):
    proc = gt_output(error=error, code=code)
    proc.stderr = "prefix\n" + proc.stderr
    api = GtApi(GT_URL, run=lambda *a, **kw: proc)
    with pytest.raises(ApiError) as exc:
        api.request("GET", "/user")
    assert exc.value.kind == kind and AUTH_FIXTURE not in str(exc.value)
    if kind == "auth":
        assert f"gt auth login --host {GT_URL}" in str(exc.value)


def test_gt_api_headerless_http_status_is_still_a_response():
    proc = gt_output(error={"status": 404, "message": "missing"}, code=1)
    assert GtApi(GT_URL, run=lambda *a, **kw: proc).request("GET", "/user") == (404, {"message": "missing"})


def test_gt_api_pins_host_and_user_preserves_query_and_sends_body_on_stdin(monkeypatch, isolated_env):
    for name in ("GITEA_TOKEN", "GITEA_CLI_REPO", "GITEA_CLI_USER"):
        monkeypatch.setenv(name, "not-the-selected-credential")
    calls = []

    def run(cmd, **kw):
        calls.append((cmd, kw["input"]))
        assert kw["env"]["HOME"] == str(isolated_env)
        assert kw["env"]["GITEA_CLI_CONFIG_DIR"] == str(isolated_env / "gt")
        assert kw["env"]["GITEA_CLI_NO_UPDATE_NOTIFIER"] == "1"
        assert kw["env"]["GITEA_CLI_COLOR"] == "never"
        assert kw["env"]["GITEA_CLI_ERROR_FORMAT"] == "json"
        assert not {"GITEA_TOKEN", "GITEA_CLI_REPO", "GITEA_CLI_USER"} & kw["env"].keys()
        return gt_output(status=204)

    monkeypatch.setattr(tforge.subprocess, "run", run)
    api = GtApi(GT_URL, user="bot")
    api.call("GET", "/repos/o/r/pulls?state=open&per_page=30")
    api.call("POST", "/repos/o/r/pulls", {"title": "題"})
    prefix = ["gt", "--no-input", "--host", GT_URL, "--user", "bot", "api", "-i", "-X"]
    assert calls[0] == ([*prefix, "GET", "repos/o/r/pulls?state=open&per_page=30"], None)
    assert calls[1][0] == [*prefix, "POST", "repos/o/r/pulls", "--input", "-"]
    assert json.loads(calls[1][1]) == {"title": "題"}


def test_probe_gt_auth_exhausts_account_availability_active_and_explicit_selection(monkeypatch):
    monkeypatch.setattr(tforge.shutil, "which", lambda *a, **kw: "gt")
    want = "https://gitea.test/service/"
    rows = []

    def run(cmd):
        assert cmd[:6] == ["gt", "--no-input", "auth", "status", "--host", want]
        assert "--verify" not in cmd
        assert cmd[cmd.index("--json") + 1].split(",") == [
            "host", "user", "active", "credential_available", "credential_store", "git_credential_helper", "method", "error"]
        assert (cmd[cmd.index("--user") + 1] if "--user" in cmd else None) == explicit
        return gt_output(data=rows)

    # 独立した候補集合と照合する。正常なら明示ユーザー（指定時）のみ、既定は active → 列挙順。
    for explicit, a_valid, b_valid, a_active, b_active, reversed_order in product((None, "a", "b", "absent"), *[(False, True)] * 5):
        eligible = {name for name, valid in (("a", a_valid), ("b", b_valid)) if valid}
        active = {name for name, on in (("a", a_active), ("b", b_active)) if on}
        order = ["b", "a"] if reversed_order else ["a", "b"]
        rows = [{"host": host, "user": explicit or "foreign", "active": True, "credential_available": True}
                for host in ("http://gitea.test/service", "https://gitea.test:444/service", "https://gitea.test/other",
                             "https://unrelated.test/service")]
        rows += [dict(host="https://GITEA.test:443/service", user=name, active=name in active, credential_available=True,
                      error=None if name in eligible else AUTH_FIXTURE, token=AUTH_FIXTURE) for name in order]
        if explicit is not None:
            eligible &= {explicit}
        expected = next((name for name in order if name in (eligible & active or eligible)), None)
        info = tforge.probe_gt_auth(want, user=explicit, run=run)
        assert (info.get("user") if info["credential_available"] else None) == expected
        assert AUTH_FIXTURE not in json.dumps(info)


def test_user_auth_exhausts_legacy_overrides_gt_fallback_and_missing_states(isolated_env, tmp_path, monkeypatch):
    paths = {name: tmp_path / name for name in ("cli", "configured", "env-file")}
    fallback = isolated_env / ".config" / "gitea-flow" / "token"
    fallback.parent.mkdir()
    old = isolated_env / ".config" / "ai-pr" / "token"
    old.parent.mkdir()
    old.write_text("never-read", encoding="utf-8")
    for name, path in paths.items():
        path.write_text(name, encoding="utf-8")
        path.chmod(0o600)
    probe_calls = []

    def probe(url, *, user, env):
        probe_calls.append((url, user))
        return {"credential_available": gt_available, "user": "bot", "error": None if gt_available else "未導入"}

    monkeypatch.setattr(tauth, "probe_gt_auth", probe)
    for cli_file, config_file, env_token, env_file, gt_available, existing, sandbox, explicit_user in product((False, True), repeat=8):
        if existing:
            fallback.write_text("fallback", encoding="utf-8")
            fallback.chmod(0o600)
        else:
            fallback.unlink(missing_ok=True)
        env = {"GITEA_CLI_USER": "bot"} if explicit_user else {}
        if env_token:
            env["GITEA_TOKEN"] = "inline"
        if env_file:
            env["GITEA_TOKEN_FILE"] = str(paths["env-file"])
        if sandbox:
            env["PI_SANDBOX_ACTIVE"] = "1"
        cfg = make_config(token_path=str(paths["configured"]) if config_file else None)
        auth = tauth.make_auth(cfg, token_file=str(paths["cli"]) if cli_file else None, env=env)
        probe_calls.clear()
        choices = [("inline", env_token), ("cli", cli_file), ("configured", config_file), ("env-file", env_file),
                   ("gt", gt_available), ("fallback", existing and not explicit_user)]
        expected = next((name for name, present in choices if present), None)
        if expected is None:
            with pytest.raises(tauth.TokenError) as exc:
                auth.make_api("gitea", GT_URL)
            assert exc.value.code == ("policy_denied" if sandbox else "not_configured")
        else:
            api = auth.make_api("gitea", GT_URL)
            if expected == "gt":
                assert isinstance(api, GtApi) and api.token == "" and api.user == "bot"
                assert auth.last_source == f"gt:bot@{GT_URL}"
            else:
                assert isinstance(api, Api) and api.token == expected
                assert auth.last_source == ("env:GITEA_TOKEN" if expected == "inline" else f"file:{paths.get(expected, fallback)}")
        assert probe_calls == ([] if any([cli_file, config_file, env_token, env_file]) else [(GT_URL, env.get("GITEA_CLI_USER"))])


@pytest.mark.parametrize("missing", [False, True])
def test_user_auth_falls_back_on_missing_gt_or_login_but_not_on_a_missing_explicit_file(isolated_env, monkeypatch, missing):
    monkeypatch.setattr(tforge.shutil, "which", lambda *a, **kw: None if missing else "gt")
    gt_calls = []
    original = subprocess.run

    def run(cmd, **kwargs):
        if cmd[0] == "gt":
            gt_calls.append(cmd)
            return gt_output(data=[])
        return original(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    default = isolated_env / ".config" / "gitea-flow" / "token"
    default.parent.mkdir()
    default.write_text(AUTH_FIXTURE, encoding="utf-8")
    default.chmod(0o600)
    assert tauth.UserAuth().make_api("gitea", GT_URL).token == AUTH_FIXTURE
    assert len(gt_calls) == int(not missing)
    with pytest.raises(tauth.TokenError, match="missing-token"):
        tauth.UserAuth(token_file=str(isolated_env / "missing-token")).make_api("gitea", GT_URL)
    assert len(gt_calls) == int(not missing)


@pytest.mark.parametrize("user", ["bot", " bot "])
def test_user_auth_does_not_fall_back_for_missing_explicit_gt_account(isolated_env, monkeypatch, user):
    monkeypatch.setattr(tforge.shutil, "which", lambda *a, **kw: "gt")
    default = isolated_env / ".config" / "gitea-flow" / "token"
    default.parent.mkdir()
    default.write_text(AUTH_FIXTURE, encoding="utf-8")

    def run(cmd, **kw):
        assert cmd[cmd.index("--user") + 1] == "bot"
        return gt_output(data=[{"host": GT_URL, "user": "other", "active": True, "credential_available": True}])

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(tauth.TokenError) as exc:
        tauth.UserAuth(env={"GITEA_CLI_USER": user}).make_api("gitea", GT_URL)
    assert exc.value.code == "not_configured"
    assert f"gt auth login --host {GT_URL}" in str(exc.value) and "--user" in str(exc.value)


@pytest.mark.parametrize("variable", ["GITEA_TOKEN", "GITEA_TOKEN_FILE"])
def test_user_auth_treats_blank_pat_overrides_as_unset(variable, monkeypatch):
    monkeypatch.setattr(tforge.shutil, "which", lambda *a, **kw: "gt")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: gt_output(
        data=[{"host": GT_URL, "user": "bot", "active": True, "credential_available": True}],
    ))
    api = tauth.UserAuth(env={variable: "   ", "GITEA_CLI_USER": "  "}).make_api("gitea", GT_URL)
    assert isinstance(api, GtApi) and api.user == "bot"


@pytest.mark.parametrize("helper,ssh,want_hint", [("configured", False, False), (None, False, True), ("none", False, True),
                                                   (False, True, False)])
def test_doctor_gt_success_reports_helper_without_secret_and_leaves_git_auth_to_git(tmp_path, monkeypatch, capsys, helper, ssh, want_hint):
    repo = make_repo(tmp_path, remote="git@gitea.test:owner/repo.git" if ssh else f"{GT_URL}/owner/repo.git")
    monkeypatch.setenv("GITEA_CLI_USER", "bot")
    monkeypatch.setattr(tforge.shutil, "which", lambda *a, **kw: "gt")
    original = subprocess.run

    def run(cmd, **kwargs):
        if cmd[0] != "gt":
            return original(cmd, **kwargs)
        assert cmd[cmd.index("--user") + 1] == "bot"
        if "auth" in cmd:
            return gt_output(data=[{"host": GT_URL, "user": "bot", "credential_available": True, "credential_store": "keyring",
                                    "git_credential_helper": helper, "method": "token", "token": AUTH_FIXTURE}])
        data = {"login": "bot"} if cmd[-1] == "user" else {"permissions": {"push": True, "admin": False}}
        return gt_output(status=200, data={**data, "token": AUTH_FIXTURE})

    monkeypatch.setattr(subprocess, "run", run)
    argv = ["doctor", "--forge", "gitea", "--cwd", str(repo), "--url", GT_URL]
    assert cli.main([*argv, "--json"]) == 0
    captured = capsys.readouterr()
    assert AUTH_FIXTURE not in captured.out + captured.err
    report = json.loads(captured.out)
    assert (report["auth_status"], report["auth_source"], report["remediation"]) == ("ok", f"gt:bot@{GT_URL}", None)
    assert report["gt"] == {"user": "bot", "credential_store": "keyring", "git_credential_helper": helper, "method": "token",
                            "scopes": None, "verified": None}
    assert ("gt auth setup-git" in str(report["hints"])) is want_hint
    assert "client" in report["protection"]["state"]
    assert cli.main(argv) == 0
    captured = capsys.readouterr()
    assert AUTH_FIXTURE not in captured.out + captured.err
    assert "認証経路: gt:bot@" in captured.out and "認証状態: ok" in captured.out
    assert ("[doctor] ヒント:" in captured.out) is want_hint
    context = cli.build_context(cli.build_parser().parse_args(argv))
    git_env, secrets = context.auth.git_env(context.api, context.target)
    assert git_env["GIT_TERMINAL_PROMPT"] == "0" and not secrets
    assert "Authorization:" not in git_env.get("GIT_CONFIG_VALUE_0", "")


def test_missing_gt_scopes_exhausts_scope_combinations():
    # スコープ名を権限へ独立に写し、関連スコープと無関係な権限の全組み合わせを照合する。
    required = {"write:repository": "repo_write", "read:user": "user_read"}
    grants = {"all": {"repo_write", "user_read"}, "write:all": {"repo_write", "user_read"},
              "write:repository": {"repo_write"}, "read:repository": {"repo_read"},
              "read:user": {"user_read"}, "write:user": {"user_read", "user_write"}, "read:issue": {"issue_read"}}
    for flags in product((False, True), repeat=len(grants)):
        scopes = [name for name, present in zip(grants, flags, strict=True) if present]
        permissions = set().union(*(grants[name] for name in scopes))
        expected = [name for name, permission in required.items() if permission not in permissions]
        for candidate in (scopes, scopes[::-1], scopes * 2):
            assert tforge.missing_gt_scopes(candidate) == expected, candidate


@pytest.mark.parametrize("scopes,verified,missing", [
    (["read:repository", "read:user"], True, ["write:repository"]),
    (["read:repository"], True, ["write:repository", "read:user"]),
    (["write:repository", "write:user"], True, []),
    (["write:repository", "read:user"], True, []),
    (["all"], True, []),
    (["write:all"], True, []),
    (None, False, []),
    ([], True, []),
])
def test_doctor_gt_checks_verified_scopes(tmp_path, monkeypatch, capsys, scopes, verified, missing):
    repo = make_repo(tmp_path)
    monkeypatch.setattr(tforge.shutil, "which", lambda *a, **kw: "gt")
    original = subprocess.run
    auth_calls = []

    def run(cmd, **kwargs):
        if cmd[0] != "gt":
            return original(cmd, **kwargs)
        if "auth" in cmd:
            auth_calls.append(cmd)
            row = {"host": GT_URL, "user": "bot", "active": True, "credential_available": True, "token": AUTH_FIXTURE}
            if "--verify" in cmd:
                row.update(scopes=scopes, verified=verified)
            return gt_output(data=[row])
        data = {"login": "bot"} if cmd[-1] == "user" else {"permissions": {"push": True, "admin": False}}
        return gt_output(status=200, data=data)

    monkeypatch.setattr(subprocess, "run", run)
    code = cli.main(["doctor", "--forge", "gitea", "--cwd", str(repo), "--json"])
    captured = capsys.readouterr()
    assert AUTH_FIXTURE not in captured.out + captured.err
    report = json.loads(captured.out)
    assert (code, report["auth_status"]) == ((1, "scope_insufficient") if missing else (0, "ok"))
    assert report["gt"]["scopes"] == scopes and report["gt"]["verified"] is verified
    verify_calls = [cmd for cmd in auth_calls if "--verify" in cmd]
    assert len(verify_calls) == 1
    verify = verify_calls[0]
    assert verify[verify.index("--user") + 1] == "bot"
    assert {"scopes", "verified"} <= set(verify[verify.index("--json") + 1].split(","))
    if missing:
        assert f"不足: {', '.join(missing)}" in " ".join(report["problems"])
        assert f"gt auth login --host {GT_URL}" in report["remediation"]
    else:
        assert not report["problems"] and report["remediation"] is None


@pytest.mark.parametrize("source,user_failure,repo_failure,push,want,detail", [
    ("env", None, None, True, "ok", None), ("file", None, None, None, "ok", None),
    ("env", 401, None, True, "auth_rejected", "read:user"), ("file", 403, None, True, "auth_rejected", "gt auth login"),
    ("env", None, 403, True, "repo_forbidden", "コラボレータ"), ("file", None, 404, True, "repo_forbidden", "repo 名"),
    ("file", None, None, False, "repo_no_push", "書き込み権限"),
    ("env", "connection", None, True, "connection_error", "ネットワーク"),
])
def test_doctor_pat_classifies_errors_and_redacts_both_formats(tmp_path, monkeypatch, capsys, source, user_failure,
                                                            repo_failure, push, want, detail):
    repo = make_repo(tmp_path)
    argv = ["doctor", "--forge", "gitea", "--cwd", str(repo)]
    if source == "env":
        monkeypatch.setenv("GITEA_TOKEN", AUTH_FIXTURE)
        want_source = "env:GITEA_TOKEN"
    else:
        file = tmp_path / "pat"
        file.write_text(AUTH_FIXTURE, encoding="utf-8")
        file.chmod(0o600)
        argv += ["--token-file", str(file)]
        want_source = f"file:{file}"
    monkeypatch.setattr(tauth, "probe_gt_auth", lambda *a, **kw: pytest.fail("明示 PAT では gt を見ない"))

    def request(self, method, path, body=None):
        assert self.token == AUTH_FIXTURE
        if path == "/user":
            if user_failure == "connection":
                raise ApiError(f"connection failed: {AUTH_FIXTURE}", kind="connection")
            if user_failure:
                return user_failure, {"message": AUTH_FIXTURE}
            return 200, {"login": f"owner-{AUTH_FIXTURE}"}
        assert path == ROOT_PATH and user_failure is None
        if repo_failure:
            return repo_failure, {"message": AUTH_FIXTURE}
        return 200, {"default_branch": f"main-{AUTH_FIXTURE}", "permissions": {"admin": False, "push": push}}

    monkeypatch.setattr(Api, "request", request)
    expected_code = 0 if want == "ok" else 1
    assert cli.main([*argv, "--json"]) == expected_code
    captured = capsys.readouterr()
    assert AUTH_FIXTURE not in captured.out + captured.err and "***" in captured.out
    report = json.loads(captured.out)
    assert (report["auth_source"], report["auth_status"]) == (want_source, want)
    assert "gt" not in report and bool(report["problems"]) is bool(expected_code)
    if detail:
        assert detail in report["remediation"]
    else:
        assert report["remediation"] is None and "client" in report["protection"]["state"]
    assert cli.main(argv) == expected_code
    captured = capsys.readouterr()
    assert AUTH_FIXTURE not in captured.out + captured.err and "***" in captured.out
    assert f"認証状態: {want}" in captured.out
    assert ("復旧案内:" in captured.out) is bool(expected_code)


@pytest.mark.parametrize("sandbox,denied,want", [({}, None, "not_configured"), ({"PIB_SANDBOX": "off"}, None, "not_configured"),
    ({"PIB_SANDBOX": "offline"}, None, "policy_denied"), ({"PI_SANDBOX_ACTIVE": "1"}, None, "policy_denied"),
    ({"MISE_STATE_DIR": "/tmp/pib-mise-state"}, None, "policy_denied"), ({}, "stat", "policy_denied"),
    ({}, "read_text", "policy_denied")])
def test_doctor_distinguishes_missing_token_from_hidden_or_denied_access(
    tmp_path, isolated_env, monkeypatch, capsys, sandbox, denied, want,
):
    repo = make_repo(tmp_path)
    monkeypatch.setattr(tauth, "probe_gt_auth", lambda *a, **kw: {"credential_available": False, "error": "gt が未導入です"})
    for key, value in sandbox.items():
        monkeypatch.setenv(key, value)
    default = isolated_env / ".config" / "gitea-flow" / "token"
    if denied:
        default.parent.mkdir()
        default.write_text(AUTH_FIXTURE, encoding="utf-8")
        original = getattr(Path, denied)

        def reject(path, *a, **kw):
            if path == default:
                raise PermissionError(AUTH_FIXTURE)
            return original(path, *a, **kw)

        monkeypatch.setattr(Path, denied, reject)
    assert cli.main(["doctor", "--forge", "gitea", "--cwd", str(repo), "--json"]) == 1
    captured = capsys.readouterr()
    assert "Traceback" not in captured.out + captured.err and AUTH_FIXTURE not in captured.out + captured.err
    report = json.loads(captured.out)
    assert report["auth_status"] == want and "gt auth login" in report["remediation"]
    assert ("通常端末" in report["remediation"]) is (want == "policy_denied")


@pytest.mark.parametrize("http", [None, 401])
def test_doctor_gt_auth_rejected_omits_both_cli_error_and_http_body(tmp_path, monkeypatch, capsys, http):
    repo = make_repo(tmp_path)
    monkeypatch.setattr(tforge.shutil, "which", lambda *a, **kw: "gt")
    original = subprocess.run

    def run(cmd, **kwargs):
        if cmd[0] != "gt":
            return original(cmd, **kwargs)
        if "auth" in cmd:
            return gt_output(data=[{"host": GT_URL, "user": "bot", "credential_available": True,
                                    "scopes": ["read:repository"], "verified": True}])
        assert cmd[-1] == "user"
        return gt_output(status=http, data={"message": AUTH_FIXTURE}, code=4,
                         error={"kind": "authentication", "code": 4, "message": AUTH_FIXTURE})

    monkeypatch.setattr(subprocess, "run", run)
    argv = ["doctor", "--forge", "gitea", "--cwd", str(repo)]
    assert cli.main([*argv, "--json"]) == 1
    captured = capsys.readouterr()
    assert AUTH_FIXTURE not in captured.out + captured.err
    report = json.loads(captured.out)
    assert report["auth_status"] == "auth_rejected"
    assert "不足: write:repository, read:user" in " ".join(report["problems"])
    assert cli.main(argv) == 1
    captured = capsys.readouterr()
    assert AUTH_FIXTURE not in captured.out + captured.err and "復旧案内:" in captured.out


# --- strict（アダプタの選択。実動作は test_tachy_v2_strict.py）------------------------------------------------------

def test_strict_selects_codeowners_gate_and_github_app_auth():
    gate = tgate.make_gate(make_config("strict", branch_prefix="ai/"))
    assert gate.name == "codeowners" and gate.branch_prefix == "ai/"
    adapter = tauth.make_auth(make_config("strict", app_profile="dotfiles-ai"))
    assert adapter.name == "github-app" and adapter.app_profile == "dotfiles-ai"
    with pytest.raises(FlowError, match="GitHub"):
        adapter.make_api("gitea", "http://gitea.test")  # strict は GitHub 専用（トークンの発行より先に拒否）
    assert tauth.make_auth(make_config("fast")).name == "user"


def test_strict_pr_and_doctor_on_a_gitea_remote_fail_closed(tmp_path, capsys):
    repo = make_repo(tmp_path)
    (repo / ".github").mkdir()
    (repo / ".github" / "tachy.toml").write_text('tier = "strict"\n', encoding="utf-8")
    assert cli.main(["pr", "--cwd", str(repo)]) == 1
    assert "GitHub" in capsys.readouterr().err
    assert cli.main(["doctor", "--cwd", str(repo)]) == 1
    out = capsys.readouterr().out
    assert "ティア: strict" in out and "ゲート: codeowners / 認証: github-app" in out and "GitHub" in out


def test_real_context_loads_two_layer_config_from_local_repos_toml(tmp_path, isolated_env, monkeypatch, capsys):
    repo = make_repo(tmp_path)
    repos = tmp_path / "repos.toml"
    repos.write_text('[repos."gitea.test/owner/repo"]\ntier = "checked"\nbase_branch = "develop"\n', encoding="utf-8")
    monkeypatch.setenv("TACHY_REPOS_CONFIG", str(repos))
    monkeypatch.setenv("GITEA_TOKEN", "t0ken")
    # API へ接続しない doctor は connect=False なので、設定の解決結果だけが見える
    monkeypatch.setattr(tauth.UserAuth, "make_api", lambda self, kind, url: (_ for _ in ()).throw(FlowError("接続しない試験")))
    assert cli.main(["doctor", "--cwd", str(repo)]) == 1
    out = capsys.readouterr().out
    assert "ティア: checked / 設定元: local" in out and "base: develop" in out and "接続しない試験" in out


# --- init -------------------------------------------------------------------------------------------------------------

def init_args(*argv: str) -> argparse.Namespace:
    return cli.build_parser().parse_args(["init", *argv])


def no_factory(*a, **k):
    raise AssertionError("emit-only ではリモートの文脈を作らない")


def test_init_fast_emit_only_generates_ci_without_commit_or_config(tmp_path, capsys):
    repo = make_repo(tmp_path, ci=False, python=True, branch=None)
    head = git(repo, "rev-parse", "HEAD")
    assert cli.main(["init", "--cwd", str(repo), "--emit-only"], context_factory=no_factory) == 0
    ci = repo / ".gitea" / "workflows" / "ci.yml"
    assert ci.is_file() and "pytest" in ci.read_text(encoding="utf-8")
    assert git(repo, "rev-parse", "HEAD") == head  # コミットしない
    assert "?? .gitea/" in git(repo, "status", "--porcelain")
    assert not (repo / ".github" / "tachy.toml").exists()  # fast は設定ファイルを置かない
    assert "emit-only" in capsys.readouterr().out


def test_init_fast_apply_commits_ci_and_applies_server_protection(tmp_path, capsys):
    repo = make_repo(tmp_path, ci=False, python=True, branch=None)
    # 保護の導出には、サーバの既定の枝に CI がある必要がある（偽 forge は CI_FILE を返す）
    forge = FakeForge("a" * 40)
    env = Env(repo, forge)
    assert env.run("init") == 0
    assert git(repo, "log", "-1", "--format=%s").startswith("ci: 最小 CI を追加（tachy）")
    assert not (repo / ".github" / "tachy.toml").exists()
    kinds = [(m, p.split("/branch_protections")[0] if "branch_protections" in p else p) for m, p, _ in forge.writes()]
    assert ("PATCH", ROOT_PATH) in kinds
    (post,) = [c for c in forge.writes() if c[0] == "POST" and c[1].endswith("/branch_protections")]
    body = post[2]
    assert body["status_check_contexts"] == ["CI / ci (pull_request)"]
    assert body["enable_push"] is False and body["required_approvals"] == 0 and body["block_admin_merge_override"] is True
    assert "ブランチ保護: 作成" in capsys.readouterr().out
    # 2 回目は CI が既にあるので何も足さず、保護も変更なし
    assert env.run("init") == 0
    assert "CI は既にあります" in capsys.readouterr().out


def test_init_fast_reports_unapplied_protection_without_failing(tmp_path, capsys):
    repo = make_repo(tmp_path, branch=None)
    forge = FakeForge("a" * 40, admin=False)
    assert Env(repo, forge).run("init") == 0
    assert "保護は未適用" in capsys.readouterr().out and forge.writes() == []


def test_init_fast_create_makes_repo_pushes_and_protects(tmp_path, capsys):
    repo = make_repo(tmp_path, python=False, branch=None, remote=None)
    forge = FakeForge("a" * 40)
    env = Env(repo, forge)
    env.ctx.target = Target("http://gitea.test", "", "repo", "origin", str(repo), "gitea")
    assert env.run("init", "--create") == 0
    out = capsys.readouterr().out
    assert "repo 作成: alice/repo (private, default=main)" in out and "remote 'origin' を追加" in out
    (create,) = [c for c in forge.writes() if c[1] == "/user/repos"]
    assert create[2] == {"name": "repo", "private": True, "default_branch": "main", "auto_init": False}
    assert git(repo, "remote", "get-url", "origin") == "http://gitea.test/alice/repo.git"
    assert env.pushes and env.pushes[0][-1] == f"{git(repo, 'rev-parse', 'main')}:refs/heads/main"
    assert any(c[1].endswith("/branch_protections") for c in forge.writes())


def test_init_without_remote_skips_server_operations(tmp_path, capsys):
    repo = make_repo(tmp_path, python=True, ci=False, branch=None, remote=None)
    assert cli.main(["init", "--cwd", str(repo)], context_factory=no_factory) == 0
    assert "サーバ側の操作は省略" in capsys.readouterr().out


def test_init_warns_and_skips_ci_when_language_is_unknown(tmp_path, capsys):
    repo = make_repo(tmp_path, ci=False, branch=None, remote=None)
    assert cli.main(["init", "--cwd", str(repo), "--emit-only"], context_factory=no_factory) == 0
    assert "警告: 最小 CI は作りません" in capsys.readouterr().out
    assert not (repo / ".gitea" / "workflows").exists()


def test_init_checked_writes_repo_config_commits_and_refuses_overwrite(tmp_path, capsys):
    repo = make_repo(tmp_path, branch=None)
    env = Env(repo, FakeForge("a" * 40, admin=False))
    assert env.run("init", "--tier", "checked", "--no-auto-merge", "--peer-review") == 0
    text = (repo / ".github" / "tachy.toml").read_text(encoding="utf-8")
    assert 'tier = "checked"' in text and "auto_merge = false" in text and "require_peer_review = true" in text
    assert git(repo, "log", "-1", "--format=%s") == "chore(tachy): checked ティアの設定を追加"
    cfg = tc.load_config(repo, (), env={}, home=tmp_path / "home")
    assert (cfg.tier, cfg.auto_merge, cfg.require_peer_review, cfg.source) == ("checked", False, True, "repo")
    assert env.forge.writes() == []  # --no-auto-merge はサーバ設定に触れない
    # 既存ファイルは --force なしでは上書きしない
    assert env.run("init", "--tier", "checked") == 1
    assert "既にあります" in capsys.readouterr().err
    assert env.run("init", "--tier", "checked", "--force") == 0
    assert "auto_merge" not in (repo / ".github" / "tachy.toml").read_text(encoding="utf-8")


def test_init_checked_default_applies_protection_like_fast(tmp_path):
    repo = make_repo(tmp_path, branch=None)
    forge = FakeForge("a" * 40)
    assert Env(repo, forge).run("init", "--tier", "checked") == 0
    assert any(c[1].endswith("/branch_protections") for c in forge.writes())


def test_init_checked_local_upserts_repos_toml_and_preserves_other_entries(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path, branch=None)
    repos = tmp_path / "cfg" / "repos.toml"
    repos.parent.mkdir()
    repos.write_text('# 私の設定\n[repos."other/one"]\ntier = "strict"\n', encoding="utf-8")
    monkeypatch.setenv("TACHY_REPOS_CONFIG", str(repos))
    env = Env(repo, FakeForge("a" * 40, admin=False))
    assert env.run("init", "--tier", "checked", "--local", "--no-auto-merge") == 0
    text = repos.read_text(encoding="utf-8")
    assert text.startswith("# 私の設定") and '[repos."other/one"]' in text and '[repos."gitea.test/owner/repo"]' in text
    assert not (repo / ".github" / "tachy.toml").exists()
    cfg = tc.load_config(repo, ("gitea.test/owner/repo", "owner/repo"), env={"TACHY_REPOS_CONFIG": str(repos)}, home=tmp_path / "home")
    assert (cfg.tier, cfg.auto_merge, cfg.source) == ("checked", False, "local")
    assert env.run("init", "--tier", "checked", "--local") == 1  # 既存エントリは --force なしでは置き換えない
    assert "既に" in capsys.readouterr().err
    assert env.run("init", "--tier", "checked", "--local", "--force", "--peer-review") == 0
    text = repos.read_text(encoding="utf-8")
    assert text.count('[repos."gitea.test/owner/repo"]') == 1 and "require_peer_review = true" in text and "other/one" in text
    assert "auto_merge = false" not in text.split('[repos."gitea.test/owner/repo"]')[1]


def test_init_option_conflicts_fail_early(tmp_path, capsys):
    repo = make_repo(tmp_path, branch=None)
    for argv in (["--tier", "fast", "--local"], ["--tier", "strict", "--local"], ["--tier", "fast", "--peer-review"],
                 ["--tier", "strict", "--no-auto-merge"]):
        assert cli.main(["init", "--cwd", str(repo), *argv], context_factory=no_factory) == 1


def test_init_create_conflicts_with_emit_only(tmp_path):
    repo = make_repo(tmp_path, branch=None, remote=None)
    assert cli.main(["init", "--cwd", str(repo), "--create", "--emit-only"], context_factory=no_factory) == 1
    assert cli.main(["init", "--cwd", str(repo), "--create", "--tier", "strict"], context_factory=no_factory) == 1


def test_init_strict_emit_only_generates_template_that_validates(tmp_path, capsys):
    repo = make_repo(tmp_path, branch=None)
    assert cli.main(["init", "--cwd", str(repo), "--tier", "strict", "--emit-only"], context_factory=no_factory) == 0
    path = repo / ".github" / "tachy.toml"
    cfg = tc.load_config(repo, (), env={}, home=tmp_path / "home")
    assert (cfg.tier, cfg.gate, cfg.auth_mode, cfg.source) == ("strict", "codeowners", "github-app", "repo")
    assert "CODEOWNERS" in path.read_text(encoding="utf-8")
    assert "生成（未コミット）: .github/tachy.toml" in capsys.readouterr().out
    assert (repo / ".github" / "tachy.toml").is_file() and "tachy.toml" not in git(repo, "ls-files")  # 未コミット
    assert cli.main(["init", "--cwd", str(repo), "--tier", "strict", "--emit-only"], context_factory=no_factory) == 1  # 上書き拒否


def test_init_strict_default_mode_is_emit_only(tmp_path):
    repo = make_repo(tmp_path, branch=None)
    assert cli.main(["init", "--cwd", str(repo), "--tier", "strict"], context_factory=no_factory) == 0
    assert (repo / ".github" / "tachy.toml").is_file()


def test_init_strict_apply_requires_human_tty_and_a_github_remote(tmp_path, capsys):
    repo = make_repo(tmp_path, branch=None)
    # 非 TTY（pytest の標準入出力・CI・AI）は使い方エラー（終了コード 2）で拒否し、何も書かない
    assert cli.main(["init", "--cwd", str(repo), "--tier", "strict", "--apply"], context_factory=no_factory) == 2
    assert "TTY" in capsys.readouterr().err
    assert not (repo / ".github" / "tachy.toml").exists()
    # TTY でも、GitHub 以外の remote（Gitea）では適用しない
    args = init_args("--cwd", str(repo), "--tier", "strict", "--apply")
    with pytest.raises(FlowError, match="GitHub"):
        onboard.cmd_init(args, context_factory=no_factory, env={}, is_tty=lambda: True)
    assert not (repo / ".github" / "tachy.toml").exists()


def test_tachy_cli_entry_point_runs_as_a_script(tmp_path):
    proc = subprocess.run([sys.executable, str(SCRIPTS / "tachy_cli.py"), "--help"], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0 and "init,pr,bundle,check,doctor,status,cleanup" in proc.stdout
    bad = subprocess.run([sys.executable, str(SCRIPTS / "tachy_cli.py"), "finish"], capture_output=True, text=True, encoding="utf-8")
    assert bad.returncode == 2


def test_workflow_parsing_accepts_quoted_on_key_used_by_yamllint_truthy_rule():
    from tachy.workflow import on_events, parse_workflow

    lines = ['"on":', "  push:", "    branches: [main]", "  pull_request:"]
    assert on_events(lines) == {"push", "pull_request"}
    assert on_events(["'on': [push]"]) == {"push"}
    wf = parse_workflow("ci.yml", 'name: ci\n"on":\n  pull_request:\njobs:\n  gate:\n    name: ci-gate\n')
    assert wf.on_pull_request and [j.name for j in wf.jobs] == ["ci-gate"]


# === 独立監査（BLOCK）への修正の回帰試験 =======================================================================================

def commit_on_main(repo: Path, rel: str, text: str) -> None:
    """作業ブランチ（ai/x）を保ったまま、main に設定ファイルを 1 コミット足し、作業ブランチへ取り込む。"""
    git(repo, "switch", "-q", "main")
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"chore: {rel}")
    git(repo, "switch", "-q", "ai/x")
    git(repo, "merge", "-q", "--no-edit", "main")


# --- P1-1: strict の forge 操作の拒否と、base の設定からの格下げ禁止 ----------------------------------------------------------

@pytest.mark.parametrize("argv", [["pr"], ["bundle", "land", "x"], ["status"], ["cleanup"], ["doctor"]])
def test_strict_operations_on_a_non_github_remote_fail_closed(tmp_path, capsys, argv):
    repo = make_repo(tmp_path)
    (repo / ".github").mkdir()
    (repo / ".github" / "tachy.toml").write_text('tier = "strict"\n', encoding="utf-8")
    assert cli.main([*argv, "--cwd", str(repo)]) == 1
    captured = capsys.readouterr()
    assert "GitHub" in captured.err + captured.out


@pytest.mark.parametrize(
    ("base_toml", "cur", "needle"),
    [
        ('tier = "checked"\n', {}, "tier が checked から fast"),
        ('tier = "fast"\nauto_merge = false\n', {}, "auto_merge が false から true"),
        ('tier = "checked"\nrequire_peer_review = true\n', {"tier": "checked"}, "require_peer_review が true から false"),
    ],
)
def test_pr_refuses_a_config_weaker_than_the_base_branch(tmp_path, capsys, base_toml, cur, needle):
    repo = make_repo(tmp_path)
    commit_on_main(repo, ".github/tachy.toml", base_toml)
    forge = FakeForge(head_sha(repo))
    env = Env(repo, forge, mg=FakeMG(), **cur)
    assert env.run("pr") == 1
    assert needle in capsys.readouterr().err
    assert env.pushes == [] and forge.writes() == []
    assert env.run("bundle", "land", "x") == 1 and forge.writes() == []


def test_pr_accepts_a_config_equal_to_or_stronger_than_the_base_branch(tmp_path):
    repo = make_repo(tmp_path)
    commit_on_main(repo, ".github/tachy.toml", 'tier = "fast"\nauto_merge = true\n')
    env = Env(repo, FakeForge(head_sha(repo)), tier="checked", mg=FakeMG())
    assert env.run("pr") == 0


# --- P1-2: init の保護適用は実効設定で決める ----------------------------------------------------------------------------------

@pytest.mark.parametrize("flags", [["--no-auto-merge"], ["--peer-review"]])
def test_init_checked_never_touches_server_protection_when_effective_config_forbids_it(tmp_path, flags):
    repo = make_repo(tmp_path, branch=None)
    forge = FakeForge("a" * 40)
    assert Env(repo, forge).run("init", "--tier", "checked", *flags) == 0
    assert forge.writes() == []


def test_init_applies_protection_to_the_branch_and_checks_given_on_the_command_line(tmp_path):
    repo = make_repo(tmp_path, branch=None)
    forge = FakeForge("a" * 40)
    assert Env(repo, forge).run("init", "--branch", "main", "--check", "CI / ci (pull_request)", "--check", "Lint / l (pull_request)") == 0
    (post,) = [c for c in forge.writes() if c[0] == "POST" and c[1].endswith("/branch_protections")]
    assert post[2]["status_check_contexts"] == ["CI / ci (pull_request)", "Lint / l (pull_request)"]
    assert post[2]["branch_name"] == "main"


# --- P1-3: pre-open は公開内容と一致し、リモートへ書く操作より前 ----------------------------------------------------------------

class RecordingGate(tgate.ThreeColorGate):
    def __init__(self, mg) -> None:
        super().__init__(mg)
        self.opened: list[tgate.GateContext] = []

    def pre_open(self, ctx):
        self.opened.append(ctx)
        return super().pre_open(ctx)


def test_pre_open_receives_the_exact_sha_destination_title_and_body_that_get_published(tmp_path):
    repo = make_repo(tmp_path)
    mg = FakeMG()
    env = Env(repo, FakeForge(head_sha(repo)), tier="checked", mg=mg)
    env.ctx.gate = gate = RecordingGate(mg)
    assert env.run("pr", "--title", "feat: タイトル", "--body", "本文です") == 0
    (ctx,) = gate.opened
    assert (ctx.head_sha, ctx.base_ref, ctx.title, ctx.body) == (head_sha(repo), "refs/remotes/origin/main", "feat: タイトル", "本文です")
    assert env.forge.pr["title"] == "feat: タイトル" and env.forge.pr["body"] == "本文です"
    assert env.pushes[0][-1] == f"{head_sha(repo)}:refs/heads/ai/x"  # 明示の refspec


@pytest.mark.parametrize("result", [reds(), yellows()])
def test_bundle_child_stopped_by_pre_open_creates_no_remote_branch(tmp_path, result):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    env = Env(repo, forge, tier="checked", mg=FakeMG(pre_open=result))
    assert env.run("pr", "--base", "bundle/x") in (10, 20)
    assert forge.writes() == [] and env.pushes == []


def test_bundle_child_with_green_pre_open_creates_the_branch_only_after_the_gate(tmp_path):
    order: list[str] = []
    repo = make_repo(tmp_path)

    class OrderMG(FakeMG):
        def run_door_check(self, **kw):
            order.append(kw["door"])
            return super().run_door_check(**kw)

    forge = FakeForge(head_sha(repo))
    env = Env(repo, forge, tier="checked", mg=OrderMG(), auto_merge=False)
    original = forge.request

    def spy(method, path, body=None):
        if method == "POST" and path.endswith("/branches"):
            order.append("create-branch")
        return original(method, path, body)

    forge.request = spy  # type: ignore[method-assign]
    assert env.run("pr", "--base", "bundle/x") == 0
    assert order[:2] == ["pre-open", "create-branch"]


def test_secret_in_the_title_or_body_is_red_before_anything_is_published(tmp_path, capsys):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)), tier="checked", mg=FakeMG())
    secret = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"  # 合成（実トークンではない）
    assert env.run("pr", "--body", f"token={secret}") == 20
    captured = capsys.readouterr()
    assert secret not in captured.out + captured.err
    assert env.pushes == [] and env.forge.writes() == []


def test_no_push_requires_the_remote_branch_to_match_the_checked_sha(tmp_path, capsys):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)))
    env.remote_sha = "c" * 40
    assert env.run("pr", "--no-push") == 1
    assert "一致しません" in capsys.readouterr().err and env.forge.pr is None
    env.remote_sha = None  # リモートに無い
    assert env.run("pr", "--no-push") == 1
    env.remote_sha = head_sha(repo)
    assert env.run("pr", "--no-push") == 0 and env.pushes == []


# --- P1-4: pre-merge の PR 状態変換は fail-closed、レビュー状態を渡す -------------------------------------------------------------

def real_state(pr, repo, decision=""):
    real = tgate.load_merge_gate()
    return real.normalize_pr_state(json.dumps(tgate.pr_to_gate_json(pr, repo, decision)), expected_base_branch="main")


GOOD_PR = {"state": "open", "head": {"sha": "a" * 40, "ref": "ai/x"}, "base": {"ref": "main"}, "mergeable": True, "draft": False}


def test_missing_head_sha_is_not_filled_in_and_real_normalizer_rejects_it():
    out = tgate.pr_to_gate_json({**GOOD_PR, "head": {"ref": "ai/x"}}, {"private": True})
    assert "headSha" not in out
    st = real_state({**GOOD_PR, "head": {"ref": "ai/x"}}, {"private": True})
    assert not (st.ok and st.state == "ready_ci_green" and st.pr_head_sha == "a" * 40)
    assert "headSha" not in tgate.pr_to_gate_json({**GOOD_PR, "head": {"sha": 123}}, {"private": True})


@pytest.mark.parametrize("base", [None, {}, {"ref": ""}, {"ref": 3}, "main"])
def test_missing_base_ref_stops_with_flow_error(base):
    with pytest.raises(FlowError, match=r"base\.ref"):
        tgate.pr_to_gate_json({**GOOD_PR, "base": base}, {"private": True})


@pytest.mark.parametrize("repo_info", [{}, {"private": "yes"}, {"private": None}, {"visibility": 5}])
def test_unknown_visibility_stays_unknown_and_is_never_assumed_private(repo_info):
    out = tgate.pr_to_gate_json(GOOD_PR, repo_info)
    assert "private" not in out and out["visibility"] == "unknown"
    assert real_state(GOOD_PR, repo_info).visibility == "unknown"
    assert tgate.pr_to_gate_json(GOOD_PR, {"private": False})["private"] is False


def test_changes_requested_review_reaches_the_real_normalizer():
    st = real_state(GOOD_PR, {"private": True}, "CHANGES_REQUESTED")
    assert tgate.pr_to_gate_json(GOOD_PR, {"private": True}, "CHANGES_REQUESTED")["reviewDecision"] == "CHANGES_REQUESTED"
    assert st.changes_requested is True  # merge_gate がこの値を 🔴 判定に使う


def reviews_client(reviews):
    forge = FakeForge()
    forge.reviews = reviews
    return ForgeClient("gitea", forge, "owner", "repo")


def test_review_decision_aggregates_the_latest_review_per_reviewer():
    r = lambda i, who, state, **kw: {"id": i, "user": {"login": who}, "state": state, **kw}  # noqa: E731
    assert reviews_client([]).review_decision(7) == ""
    assert reviews_client([r(1, "a", "APPROVED")]).review_decision(7) == "APPROVED"
    assert reviews_client([r(1, "a", "APPROVED"), r(2, "b", "REQUEST_CHANGES")]).review_decision(7) == "CHANGES_REQUESTED"
    assert reviews_client([r(1, "b", "REQUEST_CHANGES"), r(2, "b", "APPROVED")]).review_decision(7) == "APPROVED"  # 同一人の最新
    assert reviews_client([r(2, "b", "APPROVED"), r(1, "b", "REQUEST_CHANGES")]).review_decision(7) == "APPROVED"  # 順不同でも id が最新
    assert reviews_client([r(1, "a", "APPROVED"), r(2, "a", "COMMENT")]).review_decision(7) == "APPROVED"  # コメントは状態を変えない
    assert reviews_client([r(1, "b", "REQUEST_CHANGES", dismissed=True)]).review_decision(7) == ""
    with pytest.raises(FlowError):
        reviews_client(["not-a-dict"]).review_decision(7)


def test_changes_requested_on_the_forge_blocks_the_merge_end_to_end(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    forge.reviews = [{"id": 1, "user": {"login": "peer"}, "state": "REQUEST_CHANGES"}]
    mg = FakeMG()
    env = Env(repo, forge, tier="checked", mg=mg)
    env.run("pr")
    assert "CHANGES_REQUESTED" in json.dumps(json.loads((repo / ".tmp" / "tachy" / "pr-7.json").read_text(encoding="utf-8")))
    assert mg.pr_state.changes_requested is True


def test_review_fetch_failure_stops_before_pre_merge(tmp_path):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    original = forge.request

    def failing(method, path, body=None):
        if "/reviews" in path:
            return 500, {"message": "boom"}
        return original(method, path, body)

    forge.request = failing  # type: ignore[method-assign]
    mg = FakeMG()
    env = Env(repo, forge, tier="checked", mg=mg)
    assert env.run("pr") == 1
    assert [c["door"] for c in mg.calls] == ["pre-open"] and forge.merges() == []


# --- P1-5: PAT の別オリジン送信防止と本文の伏せ字化 --------------------------------------------------------------------------

def serve(handler_cls):
    import http.server
    import threading

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_api_refuses_redirects_to_another_origin_and_never_sends_the_token_there():
    import http.server

    seen: list[str | None] = []

    class Sink(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    sink = serve(Sink)

    class Redirector(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{sink.server_address[1]}/stolen")
            self.end_headers()

        def log_message(self, *a):
            pass

    front = serve(Redirector)
    try:
        api = Api(f"http://127.0.0.1:{front.server_address[1]}", "synthetic-token-abc123")
        with pytest.raises(FlowError, match="別オリジン"):
            api.request("GET", "/user")
        assert seen == []
    finally:
        front.shutdown()
        sink.shutdown()


def test_same_origin_redirect_policy_rejects_downgrade_and_other_ports_but_allows_same_origin():
    import urllib.request

    from tachy.forge import SameOriginRedirect

    handler = SameOriginRedirect()
    req = urllib.request.Request("https://git.example/api/v1/user", headers={"Authorization": "token t"})
    for new in ("http://git.example/x", "https://other.example/x", "https://git.example:8443/x", "https://git.example.evil/x"):
        with pytest.raises(FlowError):
            handler.redirect_request(req, None, 302, "Found", {}, new)
    assert handler.redirect_request(req, None, 302, "Found", {}, "https://git.example/api/v1/other") is not None


def test_http_error_bodies_are_redacted_before_truncation_and_error_output():
    import http.server

    token = "synthetic-token-abc123"

    class Echo(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"message": "x" * 290 + token + " bad token"}).encode()  # 切り詰め位置をまたぐ位置にトークンを置く
            self.send_response(401)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            self.send_response(500)
            self.end_headers()
            self.wfile.write(f"oops {token}".encode())

        def log_message(self, *a):
            pass

    srv = serve(Echo)
    try:
        api = Api(f"http://127.0.0.1:{srv.server_address[1]}", token)
        status, data = api.request("GET", "/user")
        assert status == 401 and token not in json.dumps(data)
        with pytest.raises(FlowError) as e:
            api.call("GET", "/user")
        assert token not in str(e.value) and token[:8] not in str(e.value).replace("x", "")
        with pytest.raises(FlowError) as e2:
            api.call("POST", "/user")
        assert token not in str(e2.value)
    finally:
        srv.shutdown()


# --- P1-6: symlink を辿らない・原子的書き込み ---------------------------------------------------------------------------------

def symlink_or_skip(link: Path, target: Path) -> bool:
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        return False  # symlink を作れない環境（権限の無い Windows など）では、この前提の入力自体が作れない
    return True


def test_init_refuses_to_write_through_a_dangling_or_outward_symlink(tmp_path):
    repo = make_repo(tmp_path, branch=None, ci=False, python=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / ".github").mkdir()
    if not symlink_or_skip(repo / ".github" / "tachy.toml", outside / "dangling.toml"):
        return
    with pytest.raises(FlowError):
        onboard.write_repo_config(repo, 'tier = "checked"\n', force=False)
    with pytest.raises(FlowError):
        onboard.write_repo_config(repo, 'tier = "checked"\n', force=True)
    assert not (outside / "dangling.toml").exists()


def test_init_refuses_ci_generation_through_a_symlinked_directory(tmp_path):
    repo = make_repo(tmp_path, branch=None, ci=False, python=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    if not symlink_or_skip(repo / ".github", outside):
        return
    with pytest.raises(FlowError):
        onboard.write_ci_file(repo, "github", CI_FILE, run_git, commit=False)
    assert list(outside.iterdir()) == []


def test_config_writes_are_atomic_and_leave_no_fixed_tmp_name(tmp_path):
    repo = make_repo(tmp_path, branch=None)
    onboard.write_repo_config(repo, 'tier = "checked"\n', force=False)
    onboard.write_repo_config(repo, 'tier = "checked"\n# 2\n', force=True)
    assert (repo / ".github" / "tachy.toml").read_text(encoding="utf-8").endswith("# 2\n")
    assert not any(p.name.endswith(".tmp") and p.is_file() for p in (repo / ".github").iterdir())
    repos = tmp_path / "cfg" / "repos.toml"
    repos.parent.mkdir()
    onboard.upsert_local_config(repos, "owner/repo", 'tier = "checked"\n', force=False)
    assert [p.name for p in repos.parent.iterdir()] == ["repos.toml"]


def test_pre_merge_pr_json_is_not_written_through_symlinks(tmp_path):
    repo = make_repo(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / ".tmp").mkdir(exist_ok=True)
    if not symlink_or_skip(repo / ".tmp" / "tachy", outside):
        return
    gate = tgate.ThreeColorGate(FakeMG())
    ctx = tgate.GateContext(repo, "ai/x", "main", "origin", head_sha(repo))
    result = gate.pre_merge(ctx, 7, GOOD_PR, {"private": True}, "")
    assert result.exit_code == 20 and list(outside.iterdir()) == []


def test_pre_merge_pr_json_dangling_symlink_file_is_refused(tmp_path):
    repo = make_repo(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / ".tmp" / "tachy").mkdir(parents=True)
    if not symlink_or_skip(repo / ".tmp" / "tachy" / "pr-7.json", outside / "x.json"):
        return
    gate = tgate.ThreeColorGate(FakeMG())
    result = gate.pre_merge(tgate.GateContext(repo, "ai/x", "main", "origin", head_sha(repo)), 7, GOOD_PR, {"private": True}, "")
    assert result.exit_code == 20 and not (outside / "x.json").exists()


# --- P1-7: client 着地の runs_for は全ページ、不正行は FlowError --------------------------------------------------------------

def run_row(i: int, sha: str, conclusion: str = "success") -> dict[str, Any]:
    return {"id": i, "name": "CI", "event": "pull_request", "status": "completed", "conclusion": conclusion, "head_sha": sha}


def test_runs_for_reads_every_page_and_a_failure_on_a_later_page_is_not_missed(tmp_path):
    repo = make_repo(tmp_path)
    sha = head_sha(repo)
    forge = FakeForge(sha)
    forge.run_page_size = 2
    forge.runs_override = [run_row(1, sha), run_row(2, sha), run_row(3, sha), run_row(4, sha), run_row(5, sha, "failure")]
    fc = ForgeClient("gitea", forge, "owner", "repo")
    runs = fc.runs_for(sha)
    assert len(runs) == 5 and runs[-1].conclusion == "failure"
    env = Env(repo, forge)
    assert env.run("pr", "--mode", "client") == 4  # 3 ページ目にある失敗も見落として着地しない
    assert forge.merges() == []


def test_runs_for_fails_closed_when_pagination_never_finishes_or_total_is_not_reached(monkeypatch):
    from tachy import forge as tforge

    sha = "a" * 40
    forge = FakeForge(sha)
    forge.run_page_size = 1
    forge.runs_override = [run_row(i, sha) for i in range(1, 6)]
    monkeypatch.setattr(tforge, "MAX_PAGES", 3)
    fc = ForgeClient("gitea", forge, "owner", "repo")
    with pytest.raises(FlowError, match="上限"):
        fc.runs_for(sha)


@pytest.mark.parametrize(
    "rows",
    [
        ["not-a-dict"],
        [{"name": "CI", "status": "completed", "conclusion": "success", "head_sha": "a" * 40}],  # id 欠落
        [{"id": 1, "name": "CI", "conclusion": "success", "head_sha": "a" * 40}],  # status 欠落
        [{"id": 1, "status": "completed", "conclusion": "success"}],  # head_sha 欠落
        [{"id": 1, "status": "completed", "conclusion": "success", "head_sha": "b" * 40}],  # 別の HEAD
        [{"id": 1, "status": "completed", "conclusion": 5, "head_sha": "a" * 40}],  # conclusion の型不正
    ],
)
def test_parse_runs_rejects_malformed_or_foreign_rows(rows):
    from tachy.common import parse_runs

    with pytest.raises(FlowError):
        parse_runs({"workflow_runs": rows}, "a" * 40)
    with pytest.raises(FlowError):
        parse_runs({"workflow_runs": "x"}, "a" * 40)


# --- P2-9/10: 引数・forge 応答の検証と `--` ---------------------------------------------------------------------------------

@pytest.mark.parametrize("argv", [["pr", "--base=-x"], ["pr", "--head=--upload-pack=evil"], ["init", "--branch=-b"],
                                  ["pr", "--remote=--upload-pack=x"], ["pr", "--base", "a..b"], ["init", "--remote=-evil"]])
def test_option_like_branch_and_remote_names_are_rejected_before_any_git_or_forge_call(tmp_path, capsys, argv):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)))
    assert env.run(*argv) == 1
    assert "不正" in capsys.readouterr().err
    assert env.pushes == [] and env.forge.writes() == []


def test_forge_responses_with_unsafe_branch_names_are_rejected():
    forge = FakeForge()
    forge.default = "--upload-pack=x"
    with pytest.raises(FlowError, match="default_branch"):
        ForgeClient("gitea", forge, "owner", "repo").repo_info()
    with pytest.raises(FlowError, match=r"head\.ref"):
        ForgeClient.checked_pr({"head": {"ref": "-x"}, "base": {"ref": "main"}})
    with pytest.raises(FlowError, match=r"base\.ref"):
        ForgeClient.checked_pr({"head": {"ref": "ai/x"}, "base": {"ref": "a..b"}})


def test_git_calls_that_take_user_supplied_names_use_double_dash(tmp_path):
    repo = make_repo(tmp_path)
    env = Env(repo, FakeForge(head_sha(repo)))
    calls: list[list[str]] = []
    inner = env.ctx.git

    def spy(args, *, cwd=None, env=None):
        calls.append(list(args))
        return inner(args, cwd=cwd, env=env)

    env.ctx.git = spy
    assert env.run("pr") == 0
    pushes = [c for c in calls if c[:1] == ["push"]]
    assert pushes and all("--" in c for c in pushes)
    assert all("--" in c for c in calls if c[:2] == ["remote", "get-url"])


# === 2 回目の独立監査（BLOCK）への修正の回帰試験 =================================================================================

def side_commit(repo: Path, files: dict[str, str]) -> str:
    """作業ブランチを動かさず、main から分岐した（remote の最新を模した）コミットを作ってその SHA を返す。"""
    git(repo, "switch", "-q", "main")
    git(repo, "switch", "-q", "-c", "remote-main")
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "chore: remote side")
    sha = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-q", "ai/x")
    return sha


# --- P1-1: 信頼済み base ポリシーの取得は fail-closed -------------------------------------------------------------------------

def test_base_fetch_failure_stops_without_falling_back_to_stale_refs(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    env = Env(repo, forge, tier="checked", mg=FakeMG())
    env.fetch_fails = True
    assert env.run("pr") == 1
    assert "fetch" in capsys.readouterr().err
    assert env.pushes == [] and forge.writes() == [] and env.mg.calls == []
    assert env.run("bundle", "land", "x") == 1 and forge.writes() == []


def test_policy_is_read_from_the_fetched_remote_commit_not_from_a_stale_local_branch(tmp_path, capsys):
    repo = make_repo(tmp_path)  # ローカルの main には設定が無い
    remote_tip = side_commit(repo, {".github/tachy.toml": 'tier = "checked"\n'})
    forge = FakeForge(head_sha(repo))
    env = Env(repo, forge, mg=FakeMG())  # 手元の設定は fast
    forge.branch_shas["main"] = remote_tip  # remote の main だけが設定を持つ
    assert env.run("pr") == 1
    assert "tier が checked から fast" in capsys.readouterr().err and forge.writes() == [] and env.pushes == []


def test_a_base_without_a_config_is_distinguished_from_an_unreadable_config(tmp_path, capsys):
    repo = make_repo(tmp_path)
    assert Env(repo, FakeForge(head_sha(repo))).run("pr", "--dry-run") == 0  # 設定なしは通る
    bad = side_commit(repo, {".github/tachy.toml": "tier = \n"})
    env = Env(repo, FakeForge(head_sha(repo)))
    env.forge.branch_shas["main"] = bad
    assert env.run("pr", "--dry-run") == 1  # 壊れた設定は「なし」扱いにしない
    assert "TOML" in capsys.readouterr().err


def test_a_symlinked_config_on_the_base_is_refused(tmp_path, capsys):
    repo = make_repo(tmp_path)
    blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=repo, input="../outside.toml", check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout.strip()
    git(repo, "switch", "-q", "main")
    git(repo, "switch", "-q", "-c", "remote-main")
    git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},.github/tachy.toml")
    git(repo, "commit", "-q", "-m", "chore: symlink config")
    tip = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-q", "ai/x")
    env = Env(repo, FakeForge(head_sha(repo)))
    env.forge.branch_shas["main"] = tip
    assert env.run("pr", "--dry-run") == 1
    assert "通常のファイルではありません" in capsys.readouterr().err


def test_init_force_does_not_touch_the_server_when_the_existing_effective_config_forbade_it(tmp_path, capsys):
    repo = make_repo(tmp_path, branch=None)
    (repo / ".github").mkdir()
    (repo / ".github" / "tachy.toml").write_text('tier = "checked"\nauto_merge = false\n', encoding="utf-8")
    forge = FakeForge("a" * 40)
    # --force で（既定では自動マージする）新しい設定へ書き換えても、書き換え前の設定が不可だったのでサーバには触れない
    assert Env(repo, forge).run("init", "--tier", "checked", "--force") == 0
    assert forge.writes() == []
    assert "既存の実効設定" in capsys.readouterr().out
    assert 'auto_merge' not in (repo / ".github" / "tachy.toml").read_text(encoding="utf-8")  # 設定自体は書き換わっている


def test_init_force_over_an_unreadable_existing_config_does_not_touch_the_server(tmp_path, capsys):
    repo = make_repo(tmp_path, branch=None)
    (repo / ".github").mkdir()
    (repo / ".github" / "tachy.toml").write_text("tier = \n", encoding="utf-8")
    forge = FakeForge("a" * 40)
    assert Env(repo, forge).run("init", "--tier", "checked", "--force") == 0
    assert forge.writes() == [] and "読めない" in capsys.readouterr().out


# --- P1-2: 新規 bundle の初回子 PR は、検証済みの既定の枝の SHA を比較元にする -------------------------------------------------------

def test_new_bundle_first_child_uses_the_verified_default_sha_as_the_gate_base_and_creates_the_branch_after(tmp_path):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    mg = FakeMG()
    env = Env(repo, forge, tier="checked", mg=mg, auto_merge=False)
    main_sha = forge.branch_shas["main"]
    assert env.run("pr", "--base", "bundle/x") == 0
    # 未存在の bundle/x ではなく、作成元の既定の枝の追跡 ref（merge_gate が ref 名から base ブランチ名も導くため SHA は渡さない）
    assert mg.calls[0]["base_ref"] == "refs/remotes/origin/main"
    assert git(repo, "rev-parse", "refs/remotes/origin/main") == main_sha  # fetch で追跡 ref が検証済みの SHA に同期されている
    assert forge.branch_shas["bundle/x"] == main_sha  # 同じ SHA から作られている


def test_existing_bundle_is_fetched_and_its_tip_is_the_gate_base(tmp_path):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    mg = FakeMG()
    env = Env(repo, forge, tier="checked", mg=mg, auto_merge=False)
    forge.branch_shas["bundle/x"] = forge.branch_shas["main"]
    assert env.run("pr", "--base", "bundle/x") == 0
    assert mg.calls[0]["base_ref"] == "refs/remotes/origin/bundle/x"
    assert git(repo, "rev-parse", "refs/remotes/origin/bundle/x") == forge.branch_shas["bundle/x"]
    assert not [c for c in forge.writes() if c[1].endswith("/branches")]  # 既存なので作らない


def test_new_bundle_whose_tip_moved_after_creation_stops_without_deleting_the_branch(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    env = Env(repo, forge, tier="checked", mg=FakeMG(), auto_merge=False)
    original = forge.request

    def moving(method, path, body=None):
        res = original(method, path, body)
        if method == "POST" and path.endswith("/branches"):
            forge.branch_shas[body["new_branch_name"]] = "f" * 40  # 作成の瞬間に作成元が動いた
        return res

    forge.request = moving  # type: ignore[method-assign]
    assert env.run("pr", "--base", "bundle/x") == 1
    assert "動いた" in capsys.readouterr().err
    # 期待 SHA を条件にできない DELETE は並行更新の未マージ先端を消しかねないので、枝は残して止まる
    assert not [c for c in forge.calls if c[0] == "DELETE"] and "bundle/x" in forge.branch_shas
    assert forge.pr is None and env.pushes == []


class RecordingRealGate(tgate.ThreeColorGate):
    """実物の merge_gate.py を使い、2 つの扉の結果を記録する。"""

    def __init__(self) -> None:
        super().__init__()
        self.results: list[tuple[str, int, tuple[str, ...]]] = []

    def pre_open(self, ctx):
        r = super().pre_open(ctx)
        self.results.append(("pre-open", r.exit_code, r.reasons))
        return r

    def pre_merge(self, ctx, number, pr, repo, review_decision=""):
        r = super().pre_merge(ctx, number, pr, repo, review_decision)
        self.results.append(("pre-merge", r.exit_code, r.reasons))
        return r


def make_green_ready_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """main に 2 コミット（初期構築扱いを避ける）、作業ブランチに 1 コミット。実物の stamp-verify・record-review で証跡を記録済み。

    CI ランナーには gitleaks が入っていないことがあるため、実 merge_gate の gitleaks 呼び出しだけを clean に差し替える。
    """
    repo = make_repo(tmp_path, branch=None)
    (repo / "second.txt").write_text("2\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "chore: second")
    git(repo, "switch", "-q", "-c", "ai/x")
    (repo / "feature.txt").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "feat: x")
    real = tgate.load_merge_gate()
    monkeypatch.setattr(real, "_run_gitleaks", lambda *_a, **_kw: ("clean", None))
    assert real.run_stamp_verify(cwd=repo, command="pytest")[0] == 0
    assert real.run_record_review(cwd=repo, verdict="approve", reviewed_commit="HEAD")[0] == 0
    return repo


def test_real_merge_gate_goes_green_at_both_doors_for_a_normal_pr_into_main(tmp_path, monkeypatch, capsys):
    repo = make_green_ready_repo(tmp_path, monkeypatch)
    forge = FakeForge(head_sha(repo))
    env = Env(repo, forge, tier="checked")  # mg なし: 実物の merge_gate.py（FakeMG ではない）
    env.ctx.gate = gate = RecordingRealGate()
    assert env.run("pr", "--mode", "client") == 0
    assert [(d, c) for d, c, _ in gate.results] == [("pre-open", 0), ("pre-merge", 0)], gate.results
    assert len(forge.merges()) == 1 and forge.pr["merged"] is True


def test_real_merge_gate_goes_green_for_the_first_child_pr_of_a_brand_new_bundle(tmp_path, monkeypatch, capsys):
    repo = make_green_ready_repo(tmp_path, monkeypatch)
    forge = FakeForge(head_sha(repo))
    env = Env(repo, forge, tier="checked")
    env.ctx.gate = gate = RecordingRealGate()
    assert env.run("pr", "--base", "bundle/x", "--mode", "client") == 0
    assert [(d, c) for d, c, _ in gate.results] == [("pre-open", 0), ("pre-merge", 0)], gate.results
    assert "bundle/x" in forge.branch_shas and forge.pr["base"]["ref"] == "bundle/x"


def test_a_sha_as_the_gate_base_would_fail_pre_merge_with_a_base_mismatch(tmp_path, monkeypatch):
    """merge_gate は base_ref から SHA 解決と期待 base ブランチ名の両方を導く。SHA を渡す実装は、正常な PR でも必ず落ちる。"""
    repo = make_green_ready_repo(tmp_path, monkeypatch)
    real = tgate.load_merge_gate()
    head = head_sha(repo)
    pr_json = tgate.pr_to_gate_json(
        {"state": "open", "head": {"sha": head, "ref": "ai/x"}, "base": {"ref": "main"}, "mergeable": True, "draft": False},
        {"private": True}, "")
    (repo / ".tmp" / "tachy").mkdir(parents=True, exist_ok=True)
    (repo / ".tmp" / "tachy" / "pr.json").write_text(json.dumps(pr_json), encoding="utf-8")
    git(repo, "update-ref", "refs/remotes/origin/main", git(repo, "rev-parse", "main"))
    by_ref = real.run_door_check(door="pre-merge", cwd=repo, base_ref="refs/remotes/origin/main", expected_head_sha=head,
                                 pr_json_path=".tmp/tachy/pr.json", visibility="private")
    by_sha = real.run_door_check(door="pre-merge", cwd=repo, base_ref=git(repo, "rev-parse", "main"), expected_head_sha=head,
                                 pr_json_path=".tmp/tachy/pr.json", visibility="private")
    assert by_ref[0] == 0
    assert by_sha[0] == 20 and "BASE_CONFLICT_OR_DRIFT" in by_sha[1]["red_reasons"]


def test_real_gate_end_to_end_new_bundle_stops_for_evidence_not_for_base_resolution(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    env = Env(repo, forge, tier="checked")  # mg=None: 実物の merge_gate
    assert env.run("pr", "--base", "bundle/x") in (10, 20)
    out = capsys.readouterr().out
    assert "INPUT_OR_TOOL_ERROR" not in out and "BASE_CONFLICT_OR_DRIFT" not in out
    assert forge.writes() == [] and env.pushes == []


# --- P1-3: PR の宛先・作業ブランチ・repo の照合 -----------------------------------------------------------------------------

def pr_dict(**over):
    base = {"number": 7, "head": {"ref": "ai/x", "sha": "a" * 40}, "base": {"ref": "main", "repo": {"full_name": "Owner/Repo"}}}
    return {**base, **over}


def test_require_target_checks_base_head_and_repo_case_insensitively():
    fc = ForgeClient("gitea", FakeForge(), "owner", "repo")
    assert fc.require_target(pr_dict(), "main", "ai/x")
    with pytest.raises(FlowError, match="宛先"):
        fc.require_target(pr_dict(base={"ref": "release"}), "main", "ai/x")
    with pytest.raises(FlowError, match="作業ブランチ"):
        fc.require_target(pr_dict(head={"ref": "ai/evil"}), "main", "ai/x")
    with pytest.raises(FlowError, match="repo"):
        fc.require_target(pr_dict(base={"ref": "main", "repo": {"full_name": "other/repo"}}), "main", "ai/x")
    with pytest.raises(FlowError):
        fc.require_target(pr_dict(base=None), "main", "ai/x")


@pytest.mark.parametrize("purpose", ["write", "read"])
def test_verify_pr_rejects_response_with_wrong_number(purpose):
    forge = FakeForge()
    forge.pr = pr_dict(number=8)
    with pytest.raises(FlowError, match=r"PR 番号.*#7.*8"):
        ForgeClient("gitea", forge, "owner", "repo").verify_pr(7, "main", "ai/x", purpose=purpose)


def test_gitea_only_read_lookup_accepts_closed_pull_ref():
    forge = FakeForge()
    pr = forge.pr = forge.prs_by_head["ai/x"] = pr_dict(state="closed", merged=True, head={"ref": "refs/pull/7/head"})
    fc = ForgeClient("gitea", forge, "owner", "repo")
    assert fc.find_pr("ai/x", "main", state="all") is pr
    assert fc.find_pr("ai/x", "main") is None
    with pytest.raises(FlowError, match="作業ブランチ"):
        fc.verify_pr(7, "main", "ai/x")
    pr.update(state="open", merged=False)
    with pytest.raises(FlowError, match="作業ブランチ"):
        fc.find_pr("ai/x", "main")


@pytest.mark.parametrize("sha_kind", ["same", "different", "missing"])
def test_land_client_checks_sha_when_pr_gone_merged(tmp_path, sha_kind):
    repo = make_repo(tmp_path)
    tip = head_sha(repo)
    head = {"ref": "refs/pull/7/head"}
    if sha_kind != "missing":
        head["sha"] = tip if sha_kind == "same" else git(repo, "rev-parse", "main")
    forge = FakeForge(tip)
    forge.pr = pr_dict(state="closed", merged=True, head=head)
    env = Env(repo, forge)
    args = argparse.Namespace(wait=5, interval=1)
    if sha_kind == "same":
        assert pipeline.land_client(env.ctx, args, 7, "ai/x", "main", expect_sha=tip) == 0
    else:
        with pytest.raises(FlowError, match=r"push した先端.*一致しません"):
            pipeline.land_client(env.ctx, args, 7, "ai/x", "main", expect_sha=tip)
    assert not forge.writes()


def retarget_on(forge: FakeForge, trigger, **mutation):
    """trigger(method, path) が真になった呼び出しの直前に、PR の宛先を書き換える（途中で改変された状況の偽装）。"""
    original = forge.request

    def hooked(method, path, body=None):
        if forge.pr is not None and trigger(method, path):
            forge.pr = {**forge.pr, **mutation}
        return original(method, path, body)

    forge.request = hooked  # type: ignore[method-assign]


@pytest.mark.parametrize("mutation", [{"base": {"ref": "release"}}, {"head": {"ref": "ai/evil", "sha": "a" * 40}},
                                      {"base": {"ref": "main", "repo": {"full_name": "evil/repo"}}}])
def test_pr_retargeted_while_waiting_never_lands(tmp_path, mutation):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    retarget_on(forge, lambda m, p: "/actions/runs" in p, **mutation)
    env = Env(repo, forge)
    assert env.run("pr", "--mode", "client") == 1
    assert forge.merges() == []


def test_pr_retargeted_right_before_the_merge_is_caught_by_the_final_check(tmp_path):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    seen = {"runs": 0}
    original = forge.request

    def hooked(method, path, body=None):
        if "/actions/runs" in path:
            seen["runs"] += 1
        res = original(method, path, body)
        if seen["runs"] and method == "GET" and path.endswith("/pulls/7") and "retargeted" not in seen:
            seen["retargeted"] = True  # poll の照合のあと、マージ直前の取り直しだけが書き換え後を見る
            forge.pr = {**forge.pr, "base": {"ref": "release"}}
        return res

    forge.request = hooked  # type: ignore[method-assign]
    assert env_run(repo, forge) == 1 and forge.merges() == []


def env_run(repo, forge):
    return Env(repo, forge).run("pr", "--mode", "client")


def test_pr_retargeted_before_auto_merge_reservation_is_not_reserved(tmp_path):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    state = {"n": 0}
    original = forge.request

    def hooked(method, path, body=None):
        res = original(method, path, body)
        if method == "GET" and path.endswith("/pulls/7"):
            state["n"] += 1
            if state["n"] == 1:
                forge.pr = {**forge.pr, "base": {"ref": "release"}}  # 予約直前の照合の「次」を見るので、取り直しで検出される
                return 200, forge.pr
        return res

    forge.request = hooked  # type: ignore[method-assign]
    assert Env(repo, forge).run("pr", "--mode", "server") == 1
    assert not [c for c in forge.writes() if c[1].endswith("/merge")]


# --- P1-4: レビュー状態の集約はホワイトリストと安全側の遷移 ---------------------------------------------------------------------

def rv(i, who, state, **kw):
    return {"id": i, "user": {"login": who}, "state": state, **kw}


@pytest.mark.parametrize("bad", [
    [rv(1, "a", "SOMETHING_NEW")], [rv(1, "a", "")], [{"id": 1, "user": {"login": "a"}}], ["x"],
    [{"id": 1, "state": "APPROVED"}], [{"id": 1, "user": {}, "state": "APPROVED"}], [{"id": 1, "user": "a", "state": "APPROVED"}],
    [{"user": {"login": "a"}, "state": "APPROVED"}], [{"id": "1", "user": {"login": "a"}, "state": "APPROVED"}],
])
def test_review_decision_rejects_unknown_states_and_unidentifiable_rows(bad):
    with pytest.raises(FlowError):
        reviews_client(bad).review_decision(7)


@pytest.mark.parametrize("later", ["COMMENT", "COMMENTED", "PENDING", "REQUEST_REVIEW"])
def test_a_change_request_is_not_cleared_by_a_later_comment_or_pending_review(later):
    got = reviews_client([rv(1, "a", "REQUEST_CHANGES"), rv(2, "a", later)]).review_decision(7)
    assert got == "CHANGES_REQUESTED"
    assert reviews_client([rv(1, "a", "CHANGES_REQUESTED"), rv(2, "a", later)]).review_decision(7) == "CHANGES_REQUESTED"


def test_a_change_request_is_cleared_only_by_approval_or_dismissal_from_the_same_reviewer():
    assert reviews_client([rv(1, "a", "REQUEST_CHANGES"), rv(2, "a", "APPROVED")]).review_decision(7) == "APPROVED"
    assert reviews_client([rv(1, "a", "CHANGES_REQUESTED"), rv(2, "a", "DISMISSED")]).review_decision(7) == ""
    other = reviews_client([rv(1, "a", "REQUEST_CHANGES"), rv(2, "b", "APPROVED")])
    assert other.review_decision(7) == "CHANGES_REQUESTED"  # 別人では解除不可
    assert reviews_client([rv(1, "a", "REQUEST_CHANGES", dismissed=True)]).review_decision(7) == ""
    both = [{"id": 1, "user": {"id": 5}, "state": "REQUEST_CHANGES"}, {"id": 2, "user": {"id": 5}, "state": "APPROVED"}]
    assert reviews_client(both).review_decision(7) == "APPROVED"


def test_review_with_user_id_only_is_identified_and_ordered_by_review_id():
    rows = [{"id": 2, "user": {"id": 5}, "state": "APPROVED"}, {"id": 1, "user": {"id": 5}, "state": "REQUEST_CHANGES"}]
    assert reviews_client(rows).review_decision(7) == "APPROVED"
    rows = [{"id": 1, "user": {"id": 5}, "state": "APPROVED"}, {"id": 2, "user": {"id": 5}, "state": "COMMENT"},
            {"id": 3, "user": {"id": 6}, "state": "REQUEST_CHANGES"}]
    assert reviews_client(rows).review_decision(7) == "CHANGES_REQUESTED"


# --- P1-5: JSON エスケープで復元されるトークンも伏せ字にする -------------------------------------------------------------------

def test_token_restored_by_json_unicode_escapes_is_redacted_after_decoding():
    import http.server

    token = "synthetic-token-abc123"
    escaped = "".join(f"\\u{ord(c):04x}" for c in token)  # 生の文字列置換をすり抜け、デコードで復元される形

    class Esc(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = ('{"message": "bad ' + escaped + ' end", "nested": [{"k": "' + escaped + '"}], "' + escaped + '": 1}').encode()
            self.send_response(401)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = serve(Esc)
    try:
        api = Api(f"http://127.0.0.1:{srv.server_address[1]}", token)
        status, data = api.request("GET", "/user")
        assert status == 401 and token not in json.dumps(data, ensure_ascii=False)
        assert "***" in data["message"]
        with pytest.raises(FlowError) as e:
            api.call("GET", "/user")
        assert token not in str(e.value)
    finally:
        srv.shutdown()


# --- P1-6: run ID の一意性と total_count の整合 -------------------------------------------------------------------------------

class PagedStub:
    """actions/runs を、台本どおりのページで返す最小の API。"""

    def __init__(self, pages: list[Any]) -> None:
        self.pages = pages

    def request(self, method, path, body=None):
        page = int(re.search(r"[?&]page=(\d+)", path).group(1))
        return (200, self.pages[page - 1]) if page <= len(self.pages) else (200, {"workflow_runs": [], "total_count": 0})

    def call(self, *a, **k):
        raise AssertionError("not used")


def runs_page(total, *ids, sha="a" * 40):
    return {"total_count": total, "workflow_runs": [run_row(i, sha) for i in ids]}


def test_runs_for_rejects_duplicate_run_ids_that_make_the_count_match_by_accident():
    fc = ForgeClient("gitea", PagedStub([runs_page(4, 1, 2), runs_page(4, 2, 3)]), "owner", "repo")
    with pytest.raises(FlowError, match="重複"):
        fc.runs_for("a" * 40)  # 件数は 4 だが固有 ID は 3 件（部分重複）


def test_runs_for_rejects_total_count_drift_between_pages_and_mismatched_totals():
    with pytest.raises(FlowError, match="total_count"):
        ForgeClient("gitea", PagedStub([runs_page(4, 1, 2), runs_page(5, 3, 4)]), "owner", "repo").runs_for("a" * 40)
    with pytest.raises(FlowError, match="total_count"):
        ForgeClient("gitea", PagedStub([runs_page(5, 1, 2), runs_page(5, 3, 4)]), "owner", "repo").runs_for("a" * 40)  # 取りこぼし
    with pytest.raises(FlowError, match="total_count"):
        ForgeClient("gitea", PagedStub([runs_page(2, 1, 2, 3)]), "owner", "repo").runs_for("a" * 40)  # 多すぎる
    assert len(ForgeClient("gitea", PagedStub([runs_page(4, 1, 2), runs_page(4, 3, 4)]), "owner", "repo").runs_for("a" * 40)) == 4


# --- P1-7: 同僚レビューを強制できない設定の拒否 ------------------------------------------------------------------------------

@pytest.mark.parametrize("body", [
    'tier = "fast"\nrequire_peer_review = true', 'tier = "fast"\ngate = "none"\nrequire_peer_review = true',
    'tier = "fast"\ngate = "three-color"\nrequire_peer_review = true',
])
def test_peer_review_without_a_gate_is_rejected_everywhere_configs_are_resolved(tmp_path, body):
    repo = make_repo(tmp_path, branch=None)
    (repo / ".github").mkdir()
    (repo / ".github" / "tachy.toml").write_text(body + "\n", encoding="utf-8")
    with pytest.raises(FlowError, match="require_peer_review"):
        tc.load_config(repo, (), env={}, home=tmp_path / "home")
    with pytest.raises(FlowError, match="require_peer_review"):
        tc.config_from_text(body, where="base", machine_tier="fast")  # base 側の設定の検証も同じ不変条件
    assert cli.main(["pr", "--cwd", str(repo)]) == 1
    assert cli.main(["bundle", "land", "x", "--cwd", str(repo)]) == 1


def test_peer_review_with_a_real_gate_is_still_allowed(tmp_path):
    cfg = tc.config_from_text('tier = "checked"\nrequire_peer_review = true\n', where="b", machine_tier="fast")
    assert cfg.require_peer_review and cfg.gate == "three-color"


# --- P2-8: repo 設定の親経路・種別の検査 ------------------------------------------------------------------------------------

def test_repo_config_with_a_dangling_or_outward_symlinked_parent_is_not_treated_as_absent(tmp_path):
    repo = make_repo(tmp_path, branch=None)
    if not symlink_or_skip(repo / ".github", tmp_path / "no-such-dir"):
        return
    with pytest.raises(FlowError, match="symlink"):
        tc.load_config(repo, (), env={}, home=tmp_path / "home")
    (repo / ".github").unlink()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "tachy.toml").write_text('tier = "checked"\n', encoding="utf-8")
    assert symlink_or_skip(repo / ".github", outside)
    with pytest.raises(FlowError, match="symlink"):
        tc.load_config(repo, (), env={}, home=tmp_path / "home")


def test_repo_config_must_be_a_regular_file(tmp_path):
    import os

    repo = make_repo(tmp_path, branch=None)
    (repo / ".github" / "tachy.toml").mkdir(parents=True)
    with pytest.raises(FlowError, match="通常のファイルではありません"):
        tc.load_config(repo, (), env={}, home=tmp_path / "home")
    (repo / ".github" / "tachy.toml").rmdir()
    if hasattr(os, "mkfifo"):
        os.mkfifo(repo / ".github" / "tachy.toml")
        with pytest.raises(FlowError, match="通常のファイルではありません"):
            tc.load_config(repo, (), env={}, home=tmp_path / "home")


# --- P2-9: init の対象ブランチは 1 回だけ解決して CI と保護の両方へ ------------------------------------------------------------------

def test_init_resolves_the_target_branch_once_from_the_forge_and_uses_it_for_ci_and_protection(tmp_path):
    repo = make_repo(tmp_path, ci=False, python=True, branch=None)
    forge = FakeForge("a" * 40, default="trunk")
    forge.branch_shas["trunk"] = git(repo, "rev-parse", "main")
    assert Env(repo, forge).run("init") == 0
    ci = next((repo / ".github" / "workflows").glob("*.yml")).read_text(encoding="utf-8") if (repo / ".github" / "workflows").exists() \
        else next((repo / ".gitea" / "workflows").glob("*.yml")).read_text(encoding="utf-8")
    assert "branches: [trunk]" in ci
    (post,) = [c for c in forge.writes() if c[0] == "POST" and c[1].endswith("/branch_protections")]
    assert post[2]["branch_name"] == "trunk"


def test_init_explicit_branch_wins_and_unsafe_forge_default_branch_is_refused(tmp_path, capsys):
    repo = make_repo(tmp_path, ci=False, python=True, branch=None)
    forge = FakeForge("a" * 40, default="trunk")
    assert Env(repo, forge).run("init", "--branch", "main") == 0
    (post,) = [c for c in forge.writes() if c[0] == "POST" and c[1].endswith("/branch_protections")]
    assert post[2]["branch_name"] == "main"
    (tmp_path / "second").mkdir()
    repo2 = make_repo(tmp_path / "second", ci=False, python=True, branch=None)
    bad = FakeForge("a" * 40, default="--upload-pack=x")
    assert Env(repo2, bad).run("init") == 1
    assert "default_branch" in capsys.readouterr().err and bad.writes() == []


# --- P2-10: pre-open に repo_info() の検証済み可視性を渡す --------------------------------------------------------------------------

@pytest.mark.parametrize(("private", "expected"), [(True, "private"), (False, "public"), (None, None), ("yes", None)])
def test_pre_open_receives_the_visibility_derived_from_repo_info(tmp_path, private, expected):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    forge.private = private
    mg = FakeMG()
    env = Env(repo, forge, tier="checked", mg=mg, auto_merge=False)
    assert env.run("pr") == 0
    assert mg.calls[0]["visibility"] == expected


# === 3 回目の独立監査（BLOCK）への修正の回帰試験 =================================================================================

# --- 取得元（git の remote）と操作先（API）の同一性 -----------------------------------------------------------------------------

@pytest.mark.parametrize("change", [{"owner": "other"}, {"repo": "other-repo"}, {"base_url": "http://evil.test"}])
def test_pr_refuses_when_the_git_remote_and_the_api_target_are_different_repos(tmp_path, capsys, change):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    env = Env(repo, forge, tier="checked", mg=FakeMG())
    for key, value in change.items():
        setattr(env.ctx.target, key, value)
    assert env.run("pr") == 1
    assert "API の操作先" in capsys.readouterr().err
    assert env.pushes == [] and forge.writes() == [] and env.mg.calls == []
    assert env.run("bundle", "land", "x") == 1 and forge.writes() == []


def test_remote_identity_is_case_insensitive_and_understands_ssh_forms(tmp_path):
    from tachy.forge import ensure_remote_matches_target, remote_identity

    assert remote_identity("https://Gitea.Test/Owner/Repo.git") == ("gitea.test", "owner", "repo")
    assert remote_identity("git@gitea.test:owner/repo.git") == ("gitea.test", "owner", "repo")
    assert remote_identity("ssh://git@gitea.test:2222/owner/repo") == ("gitea.test", "owner", "repo")
    assert remote_identity("/some/local/path.git") is None
    repo = make_repo(tmp_path, remote="git@Gitea.Test:Owner/REPO.git")
    ensure_remote_matches_target(Target("http://gitea.test", "owner", "repo", "origin", str(repo), "gitea"))
    git(repo, "remote", "set-url", "origin", "/some/local/path.git")
    with pytest.raises(FlowError, match="解釈できない"):
        ensure_remote_matches_target(Target("http://gitea.test", "owner", "repo", "origin", str(repo), "gitea"))


def test_fetched_tip_must_match_the_api_tip(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    env = Env(repo, forge)
    original = forge.request

    def hooked(method, path, body=None):
        if method == "GET" and path.endswith("/branches/main"):
            return 200, {"name": "main", "commit": {"id": "e" * 40}}  # API の先端だけが違う
        return original(method, path, body)

    forge.request = hooked  # type: ignore[method-assign]
    assert env.run("pr") == 1
    assert "API の先端" in capsys.readouterr().err and env.pushes == [] and forge.writes() == []


# --- GitHub の internal を private へ潰さない -------------------------------------------------------------------------------

@pytest.mark.parametrize(("repo_info", "expected"), [
    ({"private": True, "visibility": "internal"}, "internal"), ({"private": True, "visibility": "Public"}, "public"),
    ({"private": True, "visibility": "PRIVATE"}, "private"), ({"private": False}, "public"), ({"private": True}, "private"),
    ({"private": True, "visibility": 3}, "private"), ({"visibility": "weird"}, "unknown"), ({}, "unknown"),
])
def test_visibility_prefers_the_visibility_string_over_the_private_bool(repo_info, expected):
    assert tgate.visibility_of(repo_info) == expected


def test_internal_visibility_reaches_pre_open_and_the_real_gate_turns_it_yellow(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    forge.visibility = "internal"
    mg = FakeMG()
    env = Env(repo, forge, tier="checked", mg=mg, auto_merge=False)
    assert env.run("pr") == 0
    assert mg.calls[0]["visibility"] == "internal"
    repo2_dir = tmp_path / "real"
    repo2_dir.mkdir()
    repo2 = make_green_ready_repo(repo2_dir, monkeypatch)
    forge2 = FakeForge(head_sha(repo2))
    forge2.visibility = "internal"
    env2 = Env(repo2, forge2, tier="checked")
    env2.ctx.gate = gate = RecordingRealGate()
    assert env2.run("pr", "--mode", "client") == 10  # 黄: 人の確認なしには公開しない
    assert gate.results[0][1] == 10 and "PUBLIC_OR_UNKNOWN_VISIBILITY" in gate.results[0][2]
    assert env2.pushes == [] and forge2.writes() == []


# --- ensure_branch の競合 ----------------------------------------------------------------------------------------------------

def conflict_on_branch_create(forge: FakeForge, existing_tip: str):
    original = forge.request

    def hooked(method, path, body=None):
        if method == "POST" and path.endswith("/branches"):
            forge.calls.append((method, path, body))
            forge.branch_shas[body["new_branch_name"]] = existing_tip  # 検問のあとに、別の誰かが先に作った
            return 409, {"message": "branch already exists"}
        return original(method, path, body)

    forge.request = hooked  # type: ignore[method-assign]


def test_bundle_creation_conflict_with_a_different_tip_stops_and_keeps_the_existing_branch(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    conflict_on_branch_create(forge, "f" * 40)
    env = Env(repo, forge, tier="checked", mg=FakeMG(), auto_merge=False)
    assert env.run("pr", "--base", "bundle/x") == 1
    assert "既に存在" in capsys.readouterr().err
    assert not [c for c in forge.calls if c[0] == "DELETE"] and forge.pr is None and env.pushes == []


def test_bundle_creation_conflict_with_the_verified_tip_continues(tmp_path):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    conflict_on_branch_create(forge, git(repo, "rev-parse", "main"))
    env = Env(repo, forge, tier="checked", mg=FakeMG(), auto_merge=False)
    assert env.run("pr", "--base", "bundle/x") == 0 and forge.pr is not None


# --- base.repo.full_name は必須 ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("base", [{"ref": "main"}, {"ref": "main", "repo": None}, {"ref": "main", "repo": {}},
                                  {"ref": "main", "repo": {"full_name": None}}, {"ref": "main", "repo": {"full_name": 5}},
                                  {"ref": "main", "repo": "owner/repo"}])
def test_missing_or_null_base_repo_full_name_is_refused(base):
    fc = ForgeClient("gitea", FakeForge(), "owner", "repo")
    with pytest.raises(FlowError, match="照合できない"):
        fc.require_target(pr_dict(base=base), "main", "ai/x")


def test_pr_whose_response_lacks_base_repo_never_lands(tmp_path):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    original = forge.request

    def hooked(method, path, body=None):
        status, data = original(method, path, body)
        if isinstance(data, dict) and isinstance(data.get("base"), dict) and "ref" in data["base"]:
            data = {**data, "base": {"ref": data["base"]["ref"]}}
        return status, data

    forge.request = hooked  # type: ignore[method-assign]
    assert Env(repo, forge).run("pr", "--mode", "client") == 1 and forge.merges() == []


# --- total_count の型 -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("bad", ["2", None, True, False, -1, 1.5, [1]])
def test_runs_for_rejects_a_total_count_that_is_not_a_non_negative_integer(bad):
    page = {"total_count": bad, "workflow_runs": [run_row(1, "a" * 40)]}
    with pytest.raises(FlowError, match="total_count"):
        ForgeClient("gitea", PagedStub([page]), "owner", "repo").runs_for("a" * 40)


# === 4 回目の独立監査（BLOCK）への修正の回帰試験 =================================================================================

def remote_target(repo: Path, base_url: str = "http://gitea.test") -> Target:
    return Target(base_url, "owner", "repo", "origin", str(repo), "gitea")


def test_every_push_url_must_point_at_the_api_target(tmp_path):
    from tachy.forge import ensure_remote_matches_target

    repo = make_repo(tmp_path)
    ensure_remote_matches_target(remote_target(repo))
    git(repo, "remote", "set-url", "--push", "origin", "http://gitea.test/owner/repo.git")
    ensure_remote_matches_target(remote_target(repo))  # 同じ宛先の pushurl は通る
    git(repo, "remote", "set-url", "--push", "--add", "origin", "http://evil.test/owner/repo.git")  # 2 つ目が別ホスト
    with pytest.raises(FlowError, match=r"evil\.test"):
        ensure_remote_matches_target(remote_target(repo))
    git(repo, "config", "--unset-all", "remote.origin.pushurl")
    git(repo, "config", "--add", "remote.origin.pushurl", "http://gitea.test/other/repo.git")
    with pytest.raises(FlowError, match="other"):
        ensure_remote_matches_target(remote_target(repo))


def test_pr_with_a_swapped_pushurl_never_fetches_pushes_or_writes(tmp_path, capsys):
    repo = make_repo(tmp_path)
    git(repo, "remote", "set-url", "--push", "origin", "http://evil.test/owner/repo.git")
    forge = FakeForge(head_sha(repo))
    env = Env(repo, forge, tier="checked", mg=FakeMG())
    assert env.run("pr") == 1
    assert "evil.test" in capsys.readouterr().err and env.pushes == [] and forge.writes() == [] and env.mg.calls == []


@pytest.mark.parametrize(("remote_url", "base_url", "ok"), [
    ("http://gitea.test/owner/repo.git", "http://gitea.test", True),
    ("http://gitea.test:80/owner/repo.git", "http://gitea.test", True),  # 既定ポートは正規化して同じ
    ("https://Gitea.Test:443/Owner/Repo.git", "https://gitea.test", True),
    ("http://gitea.test:8080/owner/repo.git", "http://gitea.test", False),  # 別ポート
    ("http://gitea.test/owner/repo.git", "http://gitea.test:8080", False),
    ("http://gitea.test/git/owner/repo.git", "http://gitea.test", False),  # 別のパス接頭辞
    ("http://gitea.test/owner/repo.git", "http://gitea.test/git", False),
    ("http://gitea.test/git/owner/repo.git", "http://gitea.test/git", True),  # サブパス配備
    ("https://gitea.test/owner/repo.git", "http://gitea.test", False),  # 443 と 80
])
def test_http_remote_must_match_host_normalized_port_and_path_prefix(tmp_path, remote_url, base_url, ok):
    from tachy.forge import ensure_remote_matches_target

    repo = make_repo(tmp_path, remote=remote_url)
    target = remote_target(repo, base_url)
    if ok:
        ensure_remote_matches_target(target)
    else:
        with pytest.raises(FlowError, match="API の操作先"):
            ensure_remote_matches_target(target)


# --- 待機中に base の設定が厳格化されたら、古い許可のままマージしない ---------------------------------------------------------------

def tighten_base_during_the_wait(forge: FakeForge, tip: str):
    """CI の待機（actions/runs の取得）が始まったあとで、remote の base の先端を差し替える（設定が厳格化された状況の偽装）。"""
    original = forge.request

    def hooked(method, path, body=None):
        if "/actions/runs" in path:
            forge.branch_shas["main"] = tip
        return original(method, path, body)

    forge.request = hooked  # type: ignore[method-assign]


@pytest.mark.parametrize("config", ['tier = "checked"\n', 'tier = "fast"\nauto_merge = false\n'])
def test_fast_pr_does_not_merge_when_the_base_policy_tightened_while_waiting(tmp_path, capsys, config):
    repo = make_repo(tmp_path)
    tip = side_commit(repo, {".github/tachy.toml": config})
    forge = FakeForge(head_sha(repo))
    env = Env(repo, forge)
    tighten_base_during_the_wait(forge, tip)
    assert env.run("pr", "--mode", "client") == 1
    assert "弱くなっている" in capsys.readouterr().err and forge.merges() == []


def test_checked_pr_does_not_merge_when_peer_review_became_required_while_waiting(tmp_path, capsys):
    repo = make_repo(tmp_path)
    tip = side_commit(repo, {".github/tachy.toml": 'tier = "checked"\nrequire_peer_review = true\n'})
    forge = FakeForge(head_sha(repo))
    env = Env(repo, forge, tier="checked", mg=FakeMG())
    tighten_base_during_the_wait(forge, tip)
    assert env.run("pr") == 1
    assert "require_peer_review" in capsys.readouterr().err and forge.merges() == []


def test_unchanged_base_policy_still_lets_the_merge_through(tmp_path):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo))
    assert Env(repo, forge).run("pr", "--mode", "client") == 0 and len(forge.merges()) == 1


# --- 通常の pr の自動保護は、既存の厳しい保護を弱体化させない ------------------------------------------------------------------------

STRICT_PROTECTION = {"enable_status_check": True, "status_check_contexts": ["CI / ci (pull_request)"], "required_approvals": 2,
                     "block_on_outdated_branch": True, "block_on_rejected_reviews": True, "dismiss_stale_approvals": True}


def protection_writes(forge: FakeForge):
    return [c for c in forge.writes() if "branch_protections" in c[1]]


@pytest.mark.parametrize("protection", [
    {**STRICT_PROTECTION, "enable_status_check": False, "status_check_contexts": []},  # 必須チェックだけが無い（weak）
    {"enable_status_check": False, "required_approvals": 1},
    {"enable_status_check": False, "block_on_outdated_branch": True},
])
def test_pr_does_not_loosen_an_existing_stricter_protection_that_only_lacks_checks(tmp_path, capsys, protection):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo), protection=protection)
    assert Env(repo, forge).run("pr") == 0  # サーバ側のゲートを使わず、client で CI を待って着地する
    out = capsys.readouterr().out
    assert protection_writes(forge) == [] and "弱体化" in out and len(forge.merges()) == 1
    assert not [c for c in forge.writes() if c[0] == "PATCH"]  # repo 設定も書き換えない
    assert not [c for c in forge.writes() if c[2] and c[2].get("merge_when_checks_succeed")]  # 自動マージ予約もしない


def test_pr_does_not_loosen_a_strict_protection_when_restitching_stale_checks(tmp_path, capsys):
    from tachy import protect as tprotect

    repo = make_repo(tmp_path)
    stale = "CI / old (pull_request)"
    forge = FakeForge(head_sha(repo), protection={**STRICT_PROTECTION, "status_check_contexts": [stale]})
    env = Env(repo, forge)
    tprotect.save_applied(env.ctx.target, "main", [stale])  # この CLI が張った名前（古くなった）
    assert env.run("pr") == 0
    assert protection_writes(forge) == [] and "弱体化" in capsys.readouterr().out


def test_stricter_than_payload_lists_every_loosening_item():
    from tachy.protect import stricter_than_payload

    assert stricter_than_payload(STRICT_PROTECTION) == [
        "required_approvals=2", "block_on_outdated_branch=true", "block_on_rejected_reviews=true", "dismiss_stale_approvals=true"]
    assert stricter_than_payload({"required_approvals": 0, "block_on_outdated_branch": False}) == []
    assert stricter_than_payload(None) == [] and stricter_than_payload({"required_approvals": True}) == []


def test_pr_still_creates_or_fixes_a_plain_protection(tmp_path):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo), protection={"enable_status_check": False, "required_approvals": 0})
    assert Env(repo, forge).run("pr") == 0
    assert protection_writes(forge)  # 厳しい要件が無ければ、従来どおり必須チェックの保護へ直す


# --- GitHub のマージ後に、リモートの作業ブランチを無条件に消さない ----------------------------------------------------------------------

class RecordingGithubApi:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def request(self, method, path, body=None):
        self.calls.append((method, path))
        return 200, {}

    def call(self, *a, **k):
        raise AssertionError("not used")


def test_github_merge_never_deletes_the_remote_work_branch():
    api = RecordingGithubApi()
    assert ForgeClient("github", api, "owner", "repo").merge_pinned(7, "a" * 40, "ai/x") == ("merged", "")
    assert api.calls == [("PUT", "/repos/owner/repo/pulls/7/merge")]
    assert not [c for c in api.calls if c[0] == "DELETE" or "/git/refs/" in c[1]]


# === 5 回目の独立監査への修正の回帰試験 =========================================================================================

def test_remote_scheme_must_match_the_api_target(tmp_path):
    from tachy.forge import ensure_remote_matches_target

    repo = make_repo(tmp_path, remote="http://gitea.test:8080/owner/repo.git")
    with pytest.raises(FlowError, match="API の操作先"):
        ensure_remote_matches_target(remote_target(repo, "https://gitea.test:8080"))  # スキームだけが違う
    ensure_remote_matches_target(remote_target(repo, "http://gitea.test:8080"))
    git(repo, "config", "--add", "remote.origin.pushurl", "https://gitea.test:8080/owner/repo.git")
    with pytest.raises(FlowError, match=r"https://gitea\.test:8080"):
        ensure_remote_matches_target(remote_target(repo, "http://gitea.test:8080"))  # pushurl のスキームだけが違う


def test_protection_that_turned_stricter_between_read_and_patch_is_not_loosened(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeForge(head_sha(repo), protection={"enable_status_check": False, "required_approvals": 0})
    original = forge.request
    reads = {"n": 0}

    def hooked(method, path, body=None):
        if method == "GET" and "/branch_protections/" in path:
            reads["n"] += 1
            if reads["n"] >= 2:  # 初回の読み取りのあと、PATCH の前に厳格化された
                forge.protection = {"enable_status_check": False, "required_approvals": 1}
        return original(method, path, body)

    forge.request = hooked  # type: ignore[method-assign]
    assert Env(repo, forge).run("pr") == 0  # client に落ちて着地する
    assert reads["n"] >= 2 and protection_writes(forge) == [] and "弱体化" in capsys.readouterr().out
    assert not [c for c in forge.writes() if c[0] == "PATCH"]


def test_apply_protection_keeps_overwriting_when_preserve_stricter_is_off(tmp_path):
    from tachy import protect as tprotect

    forge = FakeForge("a" * 40, protection={"enable_status_check": False, "required_approvals": 2})
    target = Target("http://gitea.test", "owner", "repo", "origin", str(tmp_path), "gitea")
    tprotect.apply_protection(forge, target, branch="main", log=lambda *_: None)  # init などの明示操作は従来どおり
    assert protection_writes(forge)
    with pytest.raises(tprotect.GateUnavailable):
        tprotect.apply_protection(FakeForge("a" * 40, protection={"required_approvals": 2}), target, branch="main",
                                  log=lambda *_: None, preserve_stricter=True)


def test_server_reservation_rechecks_the_base_policy_right_before_reserving(tmp_path, capsys):
    repo = make_repo(tmp_path)
    tip = side_commit(repo, {".github/tachy.toml": 'tier = "fast"\nauto_merge = false\n'})
    forge = FakeForge(head_sha(repo))
    original = forge.request

    def hooked(method, path, body=None):
        res = original(method, path, body)
        if method == "POST" and path == f"{ROOT_PATH}/pulls":
            forge.branch_shas["main"] = tip  # PR 作成のあと、予約の前に base の設定が自動マージ不可になった
        return res

    forge.request = hooked  # type: ignore[method-assign]
    assert Env(repo, forge).run("pr") == 1  # 既定は server 予約
    assert "auto_merge が false から true" in capsys.readouterr().err
    assert not [c for c in forge.writes() if c[1].endswith("/merge")]  # 予約もしない
