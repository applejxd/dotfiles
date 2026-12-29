"""tachy v2 の配備入口・アセットと、使い捨て Gitea の安全境界を検証する。"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "home" / "dot_agents" / "skills" / "ai-pr-pipeline"
SANDBOX_SCRIPT = ROOT / "test" / "helpers" / "gitea_sandbox.py"
HOOK_SCRIPT = SKILL_DIR / "assets" / "pre-receive-block-workflows.sh"

_sbx_spec = importlib.util.spec_from_file_location("gitea_sandbox", SANDBOX_SCRIPT)
assert _sbx_spec is not None and _sbx_spec.loader is not None
sbx = importlib.util.module_from_spec(_sbx_spec)
sys.modules["gitea_sandbox"] = sbx
_sbx_spec.loader.exec_module(sbx)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout



def test_pre_receive_hook_blocks_non_ascii_rename_orphan_and_case_mismatch(tmp_path):
    sh = shutil.which("sh")
    if not sh:
        pytest.skip("sh が見つからない環境")

    bare = tmp_path / "bare.git"
    _git(tmp_path, "init", "--bare", "-q", "-b", "develop", str(bare))
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "develop")
    _git(work, "remote", "add", "origin", str(bare))
    (work / "readme.txt").write_text("init\n", encoding="utf-8")
    (work / ".gitea" / "workflows").mkdir(parents=True)
    (work / ".gitea" / "workflows" / "ci.yml").write_text("name: ci\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "init")
    _git(work, "push", "-q", "-u", "origin", "develop")

    def run_hook(oldrev: str, newrev: str, refname: str, pusher: str) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ, GITEA_PUSHER_NAME=pusher)
        return subprocess.run(
            [sh, str(HOOK_SCRIPT)],
            cwd=bare,
            input=f"{oldrev} {newrev} {refname}\n",
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    zero = "0" * 40

    # 1. 非 ASCII workflow 名 + 大文字小文字違いの bot 名（AI-Bot）でも拒否
    _git(work, "checkout", "-q", "-b", "ai/jp-wf", "develop")
    (work / ".gitea" / "workflows" / "日本語.yml").write_text("name: jp\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "jp wf")
    _git(work, "push", "-q", "origin", "HEAD:refs/heads/tmp-jp")
    sha_jp = _git(bare, "rev-parse", "refs/heads/tmp-jp").strip()
    r1 = run_hook(zero, sha_jp, "refs/heads/ai/jp-wf", "AI-Bot")
    assert r1.returncode != 0

    # 2. workflow の外へのリネームも拒否
    _git(work, "checkout", "-q", "-b", "ai/mv-wf", "develop")
    _git(work, "mv", ".gitea/workflows/ci.yml", "moved.yml")
    _git(work, "commit", "-q", "-m", "mv wf")
    _git(work, "push", "-q", "origin", "HEAD:refs/heads/tmp-mv")
    sha_mv = _git(bare, "rev-parse", "refs/heads/tmp-mv").strip()
    r2 = run_hook(zero, sha_mv, "refs/heads/ai/mv-wf", "ai-bot")
    assert r2.returncode != 0

    # 3. 複数コミットの孤立ブランチ（1 コミット目に workflow、先端は通常ファイル）も ls-tree で拒否
    _git(work, "checkout", "-q", "--orphan", "ai/orphan-wf")
    _git(work, "rm", "-rf", "-q", ".")
    (work / ".gitea" / "workflows").mkdir(parents=True, exist_ok=True)
    (work / ".gitea" / "workflows" / "evil.yml").write_text("name: evil\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "c1 evil")
    (work / "clean.txt").write_text("clean\n", encoding="utf-8")
    _git(work, "add", "clean.txt")
    _git(work, "commit", "-q", "-m", "c2 clean")
    _git(work, "push", "-q", "origin", "HEAD:refs/heads/tmp-orphan")
    sha_or = _git(bare, "rev-parse", "refs/heads/tmp-orphan").strip()
    r3 = run_hook(zero, sha_or, "refs/heads/ai/orphan-wf", "ai-bot")
    assert r3.returncode != 0

    # 4. 人間ユーザー（owner）なら許可
    r4 = run_hook(zero, sha_jp, "refs/heads/human/jp-wf", "owner")
    assert r4.returncode == 0



def test_gitea_sandbox_user_commands_and_safety_guards(tmp_path):
    """gitea_sandbox.py のユーザー作成コマンドが Gitea v28+ の罠と docker exec -u 語順をすべて満たし、非ローカル URL を拒否すること。"""
    cmds = sbx.build_gitea_admin_user_commands(
        container_name="tachy-gitea-test",
        exec_user="git",
        config_path="/data/gitea/conf/app.ini",
        owner_user="owner",
        owner_password="Secret!Password123",
        bot_user="ai-bot",
    )
    # 罠1・2: `docker exec -u git <container> gitea --config ...` の語順を厳守（container の後ろに -u を置かない）
    for key, argv in cmds.items():
        assert argv[:7] == ["exec", "-u", "git", "tachy-gitea-test", "gitea", "--config", "/data/gitea/conf/app.ini"], (key, argv)

    # 罠3: 人間管理者 (--admin) には --password と --must-change-password=false が付く
    co = cmds["create_owner"]
    assert "--admin" in co
    assert "--password" in co
    assert "--must-change-password=false" in co
    assert "--user-type" not in co

    # 罠4: Bot (--user-type Bot) にはパスワード系フラグを一切付けない
    cb = cmds["create_bot"]
    assert "--user-type" in cb and cb[cb.index("--user-type") + 1] == "Bot"
    for forbidden in ("--password", "--random-password", "--must-change-password", "--must-change-password=false"):
        assert forbidden not in cb, f"Bot command must not contain {forbidden}: {cb}"

    # トークン生成はどちらも --raw 付きで Bot は最小スコープ
    assert "--raw" in cmds["token_owner"]
    assert "--raw" in cmds["token_bot"]
    tb = cmds["token_bot"]
    assert tb[tb.index("--scopes") + 1] == "write:repository,write:issue,write:user"

    # owner と bot_user の同一名指定や不正名、非ループバック URL へのアクセスを拒否
    with pytest.raises(sbx.GiteaSandboxError):
        sbx._http_json("GET", "https://gitea.example.com/api/v1/version")
    with pytest.raises(sbx.GiteaSandboxError):
        sbx._validate_name("--evil", "owner")

    # CLI パーサが allow_abbrev=False で up / attach / smoke / down を備えること
    parser = sbx.build_parser()
    parsed = parser.parse_args(["smoke", "--work-dir", str(tmp_path / "w")])
    assert parsed.cmd == "smoke"
    with pytest.raises(SystemExit):
        parser.parse_args(["smoke", "--wor", "x"])



def test_gitea_sandbox_teardown_guards(tmp_path, monkeypatch):
    """down が無関係なディレクトリ・コンテナを削除拒否すること。"""
    # 1. instance.json の無いディレクトリは絶対に削除しない
    important_dir = tmp_path / "important"
    important_dir.mkdir()
    (important_dir / "keep.txt").write_text("do not delete\n", encoding="utf-8")
    with pytest.raises(sbx.GiteaSandboxError, match=r"instance\.json"):
        sbx.teardown_gitea_instance(state_dir=important_dir)
    assert (important_dir / "keep.txt").is_file()

    # 2. ラベルも tachy-gitea- 接頭辞も持たない無関係コンテナは削除拒否する
    monkeypatch.setattr(sbx, "_ensure_docker_available", lambda: ["docker"])

    def fake_docker_run(cmd, **_kwargs):
        if "inspect" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout='[{"Config": {"Labels": {}}}]', stderr="")
        raise AssertionError(f"docker rm must not be called for unlabeled container: {cmd}")

    monkeypatch.setattr(sbx, "_run", fake_docker_run)
    with pytest.raises(sbx.GiteaSandboxError, match="ラベルが無いため削除を拒否"):
        sbx.teardown_gitea_instance(container_name="myservers-web-1")



def _make_sandbox_instance_meta(tmp_path: Path) -> tuple[Path, dict[str, object]]:
    state_dir = tmp_path / "gitea-state"
    state_dir.mkdir(parents=True, exist_ok=True)
    owner_tok_file = state_dir / "owner.token"
    owner_tok_file.write_text("owner-secret-token\n", encoding="utf-8")
    meta: dict[str, object] = {
        "container": "tachy-gitea-unit",
        "base_url": "http://127.0.0.1:13099",
        "owner": "owner",
        "bot_user": "ai-bot",
        "exec_user": "git",
        "owner_token_file": str(owner_tok_file),
    }
    (state_dir / "instance.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return state_dir, meta



def _init_attach_test_repo(tmp_path: Path, name: str = "sample-repo") -> Path:
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "develop")
    _git(repo, "config", "user.name", "Owner")
    _git(repo, "config", "user.email", "owner@local.invalid")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-q", "-m", "chore: initial commit")
    return repo



def test_gitea_sandbox_disable_actions_in_up_and_attach(tmp_path, monkeypatch):
    """up / attach / smoke の --disable-actions が環境変数と Gitea リポ設定 API (has_actions: false) を正しく制御すること。"""
    # 1. provision_gitea_instance: 既定は ENABLED=true、disable_actions=True で ENABLED=false
    #    ※ autouse の isolate_host_git_config を壊さないよう monkeypatch.context() に隔離する
    seen_run_cmds: list[list[str]] = []

    def fake_up_run(cmd, **_kwargs):
        argv = list(cmd)
        if "inspect" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "No such object")
        if "run" in argv:
            seen_run_cmds.append(argv)
            return subprocess.CompletedProcess(argv, 0, "container-id\n", "")
        if "generate-access-token" in argv:
            return subprocess.CompletedProcess(argv, 0, "0123456789abcdef0123456789abcdef\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    with monkeypatch.context() as m:
        m.setattr(sbx, "_ensure_docker_available", lambda: ["docker"])
        m.setattr(sbx, "_run", fake_up_run)
        m.setattr(sbx, "_wait_gitea_ready", lambda _url: "28.4.0")
        m.setattr(sbx, "_detect_container_exec_context", lambda *_a: ("git", "/data/gitea/conf/app.ini"))

        meta_default = sbx.provision_gitea_instance(
            state_dir=tmp_path / "up-def",
            container_name="tachy-gitea-def",
            port=13101,
        )
        assert meta_default["actions_enabled"] is True
        assert "GITEA__actions__ENABLED=true" in seen_run_cmds[-1]

        meta_off = sbx.provision_gitea_instance(
            state_dir=tmp_path / "up-off",
            container_name="tachy-gitea-off",
            port=13102,
            disable_actions=True,
        )
        assert meta_off["actions_enabled"] is False
        assert "GITEA__actions__ENABLED=false" in seen_run_cmds[-1]

    # 2. attach_parallel_gitea_remote: 既定は has_actions を送らず、disable_actions=True のみ has_actions: False を送信
    _, inst_meta = _make_sandbox_instance_meta(tmp_path)
    repo = _init_attach_test_repo(tmp_path)

    patch_bodies: list[dict[str, object]] = []
    patch_response_override: dict[str, object] = {}

    def fake_http(method, url, *, token=None, body=None, timeout=15.0):
        if method == "GET" and url.endswith("/repos/owner/sample-repo"):
            return 404, {}
        if method == "POST" and url.endswith("/user/repos"):
            return 201, {}
        if method == "PATCH" and url.endswith("/repos/owner/sample-repo"):
            assert isinstance(body, dict)
            patch_bodies.append(dict(body))
            return 200, dict(patch_response_override)
        if method == "PUT" and "/collaborators/" in url:
            return 204, {}
        if method == "POST" and url.endswith("/branch_protections"):
            return 201, {}
        raise AssertionError(f"unexpected HTTP: {method} {url}")

    with monkeypatch.context() as m:
        m.setattr(sbx, "_ensure_docker_available", lambda: ["docker"])
        m.setattr(sbx, "_http_json", fake_http)
        m.setattr(sbx, "_git_push_with_token", lambda *_a, **_kw: None)
        m.setattr(sbx, "_git_fetch_with_token", lambda *_a, **_kw: None)
        m.setattr(sbx, "_install_pre_receive_hook_in_container", lambda *_a: "/hook/block-workflows")

        res_default = sbx.attach_parallel_gitea_remote(repo_dir=repo, instance_meta=inst_meta)
        assert res_default["actions_disabled"] is False
        assert "profile" not in res_default
        assert "has_actions" not in patch_bodies[-1]

        patch_response_override.clear()
        patch_response_override.update({"has_actions": False})
        res_disabled = sbx.attach_parallel_gitea_remote(repo_dir=repo, instance_meta=inst_meta, disable_actions=True)
        assert res_disabled["actions_disabled"] is True
        assert patch_bodies[-1]["has_actions"] is False

        # レスポンスで has_actions=True やキー欠落が返ったら反映失敗として fail-closed エラー
        patch_response_override.clear()
        patch_response_override.update({"has_actions": True})
        with pytest.raises(sbx.GiteaSandboxError, match="has_actions=false"):
            sbx.attach_parallel_gitea_remote(repo_dir=repo, instance_meta=inst_meta, disable_actions=True)

        patch_response_override.clear()
        with pytest.raises(sbx.GiteaSandboxError, match="has_actions=false"):
            sbx.attach_parallel_gitea_remote(repo_dir=repo, instance_meta=inst_meta, disable_actions=True)

        # actions_enabled=False のコンテナではキー欠落のみ許容し、has_actions=True は依然拒否
        meta_global_off = dict(inst_meta, actions_enabled=False)
        res_global_off = sbx.attach_parallel_gitea_remote(
            repo_dir=repo,
            instance_meta=meta_global_off,
            disable_actions=True,
        )
        assert res_global_off["actions_disabled"] is True

    # 3. run_full_parallel_smoke(..., disable_actions=True) が attach へ disable_actions=True を伝搬すること
    smoke_seen_disable: list[bool] = []
    _, smoke_meta = _make_sandbox_instance_meta(tmp_path / "smk-meta")
    smoke_meta["bot_token_file"] = str(tmp_path / "smk-meta" / "bot.token")
    Path(str(smoke_meta["bot_token_file"])).write_text("bot-tok\n", encoding="utf-8")

    class _StopAfterAttach(RuntimeError):
        pass

    def fake_smoke_attach(**kwargs):
        smoke_seen_disable.append(bool(kwargs.get("disable_actions")))
        raise _StopAfterAttach("stop")

    with monkeypatch.context() as m:
        m.setattr(sbx, "_ensure_docker_available", lambda: ["docker"])
        m.setattr(sbx, "provision_gitea_instance", lambda **_kw: smoke_meta)
        m.setattr(sbx, "attach_parallel_gitea_remote", fake_smoke_attach)
        orig_run = sbx._run
        m.setattr(
            sbx,
            "_run",
            lambda cmd, **kw: (
                subprocess.CompletedProcess(cmd, 0, "", "") if cmd and cmd[0] == "docker" else orig_run(cmd, **kw)
            ),
        )
        with pytest.raises(_StopAfterAttach):
            sbx.run_full_parallel_smoke(work_root=tmp_path / "smk-work", disable_actions=True)
    assert smoke_seen_disable == [True]



def test_layer4_reviewer_external_directory_deny_and_tmp_review_docs():
    """層 4: reviewer の deny を保ち、スキルと仕様から監査資料の共通指示へたどれる。"""
    reviewer_md = (ROOT / "home" / "dot_pi" / "agent" / "agents" / "reviewer.md").read_text(encoding="utf-8")
    assert "external_directory: deny" in reviewer_md
    heading = "独立監査と権限境界"
    common = (ROOT / "home" / ".chezmoitemplates" / "agent-instructions-common.md").read_text(encoding="utf-8")
    assert f"## {heading}\n" in common
    for doc_path in (
        SKILL_DIR / "SKILL.md",
        SKILL_DIR / "references" / "t3-github-flow.md",
        ROOT / "docs" / "spec" / "agent-config-generation.md",
    ):
        body = doc_path.read_text(encoding="utf-8")
        assert heading in body, str(doc_path)


@pytest.mark.parametrize("name, eol", [("executable_tachy", b"\n"), ("tachy.cmd", b"\r\n")])
def test_tachy_wrappers_target_v2_with_native_line_endings(name, eol):
    data = (ROOT / "home" / "dot_local" / "bin" / name).read_bytes()
    assert b"\n" not in data.replace(eol, b"") and b"\r" not in data.replace(eol, b"")
    assert b"tachy_cli.py" in data
    assert (SKILL_DIR / "scripts" / "tachy_cli.py").is_file()
    assert (SKILL_DIR / "scripts" / "merge_gate.py").is_file()
    assert (SKILL_DIR / "scripts" / "tachy" / "__init__.py").is_file()
