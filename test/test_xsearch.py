"""xsearch (Grok Build CLI + FxTwitter ハイブリッド MCP) の単体テスト (通信・外部実行なし)。"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE_PATH = ROOT / "home" / "dot_config" / "agents" / "xsearch" / "core.py"
SRV_PATH = ROOT / "home" / "dot_config" / "agents" / "xsearch" / "mcp_server.py"

_spec_core = importlib.util.spec_from_file_location("xsearch_core_test", CORE_PATH)
assert _spec_core and _spec_core.loader
xcore = importlib.util.module_from_spec(_spec_core)
sys.modules["xsearch_core_test"] = xcore
_spec_core.loader.exec_module(xcore)

_spec_srv = importlib.util.spec_from_file_location("xsearch_srv_test", SRV_PATH)
assert _spec_srv and _spec_srv.loader
xsrv = importlib.util.module_from_spec(_spec_srv)
sys.modules["xsearch_srv_test"] = xsrv
_spec_srv.loader.exec_module(xsrv)


def _snowflake_for_utc(year: int, month: int, day: int, hour: int = 0) -> str:
    import datetime

    dt = datetime.datetime(year, month, day, hour, 0, 0, tzinfo=datetime.UTC)
    ms = int(dt.timestamp() * 1000)
    return str((ms - xcore.SNOWFLAKE_EPOCH_MS) << 22)


def test_snowflake_verification_accepts_matching_and_rejects_fabricated_ids():
    valid_id = _snowflake_for_utc(2025, 11, 1, 12)
    assert xcore.verify_snowflake_created_at(valid_id, "2025-11-01T12:00:05Z") is True
    assert xcore.verify_snowflake_created_at(valid_id, "2024-01-01T00:00:00Z") is False
    # date-only や naive ローカル時刻 (タイムゾーン無し) は誤除外しない
    assert xcore.verify_snowflake_created_at(valid_id, "2025-11-01") is True
    assert xcore.verify_snowflake_created_at(valid_id, "2025-11-01 21:00:00") is True
    # 旧連番 ID (例: 20) は判定対象外として通す
    assert xcore.verify_snowflake_created_at("20", "2006-03-21T20:50:14Z") is True


def test_parse_grok_posts_handles_concatenated_json_fences_and_filters_fabricated():
    id_ok = _snowflake_for_utc(2025, 11, 10, 9)
    id_bad = _snowflake_for_utc(2024, 1, 1, 0)
    inner = (
        '```json\n{"posts":[]}\n```\n\n'
        + json.dumps(
            {
                "posts": [
                    {
                        "post_id": id_ok,
                        "author_handle": "@alice",
                        "created_at": "2025-11-10T09:00:02Z",
                        "text": "real post",
                        "url": f"https://x.com/alice/status/{id_ok}",
                    },
                    {
                        "post_id": id_bad,
                        "author_handle": "@fake",
                        "created_at": "2025-11-10T09:00:00Z",
                        "text": "fabricated timestamp mismatch",
                    },
                ]
            }
        )
    )
    envelope = json.dumps({"type": "result", "is_error": False, "result": inner})
    posts = xcore.parse_grok_posts(envelope)
    assert len(posts) == 1
    assert posts[0].post_id == id_ok
    assert posts[0].author_handle == "alice"


def test_build_grok_command_enforces_lockdown_flags_without_json_schema(tmp_path):
    cmd = xcore.build_grok_command(
        "/usr/local/bin/grok",
        x_query="AI min_faves:100 -is:retweet",
        n=5,
        mode="top",
        search_tool="keyword",
        empty_cwd=tmp_path,
    )
    assert "--json-schema" not in cmd
    assert "--tools" not in cmd
    assert "--disable-web-search" in cmd
    assert "--no-memory" in cmd
    assert "--no-subagents" in cmd
    assert "--no-plan" in cmd
    assert "--disallowed-tools" in cmd
    assert "Bash(*)" in cmd
    assert "MCPTool(*)" in cmd
    assert str(tmp_path) in cmd


def test_build_x_query_appends_operators_and_spam_filter():
    q = xcore.build_x_query(
        "LLM benchmark",
        min_faves=500,
        min_retweets=50,
        lang="ja",
        since="2026-11-01",
        exclude_retweets=True,
        exclude_replies=True,
        exclude_spam=True,
    )
    assert "-is:retweet" in q
    assert "-is:reply" in q
    assert "min_faves:500" in q
    assert "min_retweets:50" in q
    assert "lang:ja" in q
    assert "since:2026-11-01" in q
    assert '-"抽選"' in q


@pytest.mark.parametrize("os_name", ["nt", "posix"])
def test_grok_exclusive_lock_acquires_and_releases(monkeypatch, tmp_path, os_name):
    monkeypatch.setattr(xcore, "os", SimpleNamespace(name=os_name, fstat=os.fstat))
    calls = []
    lock_op, unlock_op = object(), object()
    directory = tmp_path / "xsearch"

    if os_name == "nt":

        def locking(fd, op, length):
            assert length == 1
            assert os.lseek(fd, 0, os.SEEK_CUR) == 0
            assert os.fstat(fd).st_size == 1
            calls.append(op)

        monkeypatch.setitem(
            sys.modules, "msvcrt", SimpleNamespace(locking=locking, LK_NBLCK=lock_op, LK_UNLCK=unlock_op)
        )
    else:

        def flock(fd, op):
            assert os.fstat(fd).st_size == 0
            calls.append(op)

        monkeypatch.setitem(
            sys.modules, "fcntl", SimpleNamespace(flock=flock, LOCK_EX=lock_op, LOCK_UN=unlock_op)
        )

    with pytest.raises(RuntimeError, match="body failed"), xcore._grok_exclusive_lock(directory):
        assert calls == [lock_op]
        raise RuntimeError("body failed")
    assert calls == [lock_op, unlock_op]

    with xcore._grok_exclusive_lock(directory):
        assert calls == [lock_op, unlock_op, lock_op]
    assert calls == [lock_op, unlock_op, lock_op, unlock_op]
    assert (directory / "grok.lock").read_bytes() == (b"\0" if os_name == "nt" else b"")


def test_grok_exclusive_lock_retries_then_fails_on_windows_timeout(monkeypatch, tmp_path):
    monkeypatch.setattr(xcore, "os", SimpleNamespace(name="nt", fstat=os.fstat))
    attempts = []

    def busy_then_free(fd, op, length):
        assert length == 1
        assert os.lseek(fd, 0, os.SEEK_CUR) == 0
        attempts.append(op)
        if op == 1 and len(attempts) < 3:
            raise OSError("busy")

    monkeypatch.setitem(
        sys.modules, "msvcrt", SimpleNamespace(locking=busy_then_free, LK_NBLCK=1, LK_UNLCK=2)
    )
    with xcore._grok_exclusive_lock(tmp_path / "retry_ok", lock_timeout=2.0):
        assert attempts == [1, 1, 1]
    assert attempts == [1, 1, 1, 2]

    def always_busy(_fd, _op, _length):
        raise OSError("lock unavailable")

    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(locking=always_busy, LK_NBLCK=1, LK_UNLCK=2))
    with (
        pytest.raises(xcore.XSearchError, match="排他ロック"),
        xcore._grok_exclusive_lock(tmp_path / "timeout_ng", lock_timeout=0.05),
    ):
        pytest.fail("must not run without the Windows lock")


def test_search_x_hybrid_hydrates_filters_404_sorts_and_caches(tmp_path):
    id_viral = _snowflake_for_utc(2025, 11, 20, 10)
    id_big = _snowflake_for_utc(2025, 11, 20, 11)
    id_deleted = _snowflake_for_utc(2025, 11, 20, 12)
    grok_calls: list[list[str]] = []

    def fake_run_grok(cmd):
        grok_calls.append(cmd)
        payload = {
            "posts": [
                {"post_id": id_big, "author_handle": "big", "created_at": "2025-11-20T11:00:00Z", "text": "raw1"},
                {"post_id": id_viral, "author_handle": "small", "created_at": "2025-11-20T10:00:00Z", "text": "raw2"},
                {"post_id": id_deleted, "author_handle": "gone", "created_at": "2025-11-20T12:00:00Z", "text": "raw3"},
            ]
        }
        return 0, json.dumps({"is_error": False, "result": json.dumps(payload)}), ""

    def fake_fx(post_id: str, screen_name: str = "i"):
        if post_id == id_deleted:
            return None
        if post_id == id_viral:
            return xcore.Post(
                post_id=id_viral,
                author_handle="small",
                author_name="Small",
                author_followers=100,
                created_at="2025-11-20T10:00:00Z",
                text="viral post",
                url=f"https://x.com/small/status/{id_viral}",
                likes=500,
                retweets=100,
                bookmarks=80,
                views=50000,
                community_note="補足ノート",
                hydrated=True,
            )
        return xcore.Post(
            post_id=id_big,
            author_handle="big",
            author_name="Big",
            author_followers=1_000_000,
            created_at="2025-11-20T11:00:00Z",
            text="big account post",
            url=f"https://x.com/big/status/{id_big}",
            likes=2000,
            retweets=300,
            hydrated=True,
        )

    now_val = [1000.0]
    deps = {
        "cache_dir": tmp_path,
        "now": lambda: now_val[0],
        "find_grok": lambda: "/usr/local/bin/grok",
        "grok_authed": lambda: True,
        "run_grok": fake_run_grok,
        "fetch_post_fx": fake_fx,
        "fetch_thread_fx": lambda _pid: [],
    }
    res1 = xcore.search_x("python", n=5, sort_by="viral_ratio", deps=deps)
    assert res1["cached"] is False
    assert [p.post_id for p in res1["posts"]] == [id_viral, id_big]
    assert res1["posts"][0].community_note == "補足ノート"
    assert any("404除外" in w for w in res1["warnings"])
    assert len(grok_calls) == 1

    # 2 回目はキャッシュヒットし grok を再起動しない
    res2 = xcore.search_x("python", n=5, sort_by="viral_ratio", deps=deps)
    assert res2["cached"] is True
    assert len(grok_calls) == 1


def test_search_x_falls_back_to_grok_when_fxtwitter_fails_and_does_not_cache(tmp_path):
    pid = _snowflake_for_utc(2025, 11, 21, 8)
    calls = 0

    def fake_run(_cmd):
        nonlocal calls
        calls += 1
        payload = {
            "posts": [
                {
                    "post_id": pid,
                    "author_handle": "alice",
                    "created_at": "2025-11-21T08:00:00Z",
                    "text": "fallback text",
                }
            ]
        }
        return (
            0,
            json.dumps({"is_error": False, "result": json.dumps(payload)}),
            "",
        )

    deps = {
        "cache_dir": tmp_path,
        "now": lambda: 2000.0,
        "find_grok": lambda: "/usr/local/bin/grok",
        "grok_authed": lambda: True,
        "run_grok": fake_run,
        "fetch_post_fx": lambda _pid, _u="i": (_ for _ in ()).throw(xcore.XSearchError("fxtwitter", "HTTP 503")),
        "fetch_thread_fx": lambda _pid: [],
    }
    res = xcore.search_x("topic", deps=deps)
    assert len(res["posts"]) == 1
    assert res["posts"][0].hydrated is False
    assert res["posts"][0].text == "fallback text"
    assert any("FxTwitter失敗" in w for w in res["warnings"])
    # 縮退応答はキャッシュされないため 2 回目も再取得する
    res2 = xcore.search_x("topic", deps=deps)
    assert res2["cached"] is False
    assert calls == 2


def test_search_x_blocks_secret_query(tmp_path):
    deps = {
        "cache_dir": tmp_path,
        "now": lambda: 1000.0,
        "find_grok": lambda: "/usr/local/bin/grok",
        "grok_authed": lambda: True,
        "run_grok": lambda _cmd: pytest.fail("should not run grok"),
        "fetch_post_fx": lambda _pid, _u="i": None,
        "fetch_thread_fx": lambda _pid: [],
    }
    with pytest.raises(xcore.XSearchError, match="blocked"):
        xcore.search_x("AKIA1234567890ABCDEF", deps=deps)


def test_fxtwitter_ssrf_blocks_non_public_ip():
    def fake_private_resolver(_host, _port, **_kw):
        return [(2, 1, 6, "", ("127.0.0.1", 443))]

    with pytest.raises(xcore.XSearchError, match="blocked"):
        xcore.fx_get_json("/x/status/20", resolver=fake_private_resolver)


def test_mcp_tools_list_hides_x_search_when_grok_unavailable():
    deps_no_grok = {
        "find_grok": lambda: None,
        "grok_authed": lambda: False,
    }
    out = io.StringIO()
    xsrv.serve(
        [json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})],
        out,
        get_deps=lambda: deps_no_grok,
    )
    resp = json.loads(out.getvalue().strip())
    names = [t["name"] for t in resp["result"]["tools"]]
    assert names == ["x_post", "x_thread"]

    deps_with_grok = {
        "find_grok": lambda: "/usr/local/bin/grok",
        "grok_authed": lambda: True,
    }
    out2 = io.StringIO()
    xsrv.serve(
        [json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})],
        out2,
        get_deps=lambda: deps_with_grok,
    )
    resp2 = json.loads(out2.getvalue().strip())
    names2 = [t["name"] for t in resp2["result"]["tools"]]
    assert names2 == ["x_search", "x_post", "x_thread"]


def test_mcp_x_post_and_x_thread_roundtrip():
    sample = xcore.Post(
        post_id="20",
        author_handle="jack",
        author_name="jack",
        author_followers=6000000,
        created_at="Tue Mar 21 20:50:14 +0000 2006",
        text="just setting up my twttr",
        url="https://x.com/jack/status/20",
        likes=100,
        retweets=50,
        hydrated=True,
    )
    deps = {
        "find_grok": lambda: None,
        "grok_authed": lambda: False,
        "fetch_post_fx": lambda pid, _u="i": sample if pid == "20" else None,
        "fetch_thread_fx": lambda pid: [sample] if pid == "20" else [],
    }
    out = io.StringIO()
    xsrv.serve(
        [
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "x_post", "arguments": {"url_or_id": "https://x.com/jack/status/20"}},
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "x_thread", "arguments": {"url_or_id": "20"}},
                }
            ),
        ],
        out,
        get_deps=lambda: deps,
    )
    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    assert lines[0]["result"]["isError"] is False
    assert "just setting up my twttr" in lines[0]["result"]["content"][0]["text"]
    assert lines[1]["result"]["isError"] is False
    assert "# x_thread: 20 (1 件)" in lines[1]["result"]["content"][0]["text"]


@pytest.mark.parametrize("use_websearch_peer", [True, False])
def test_xsearch_check_query_blocks_secrets_even_without_websearch_import(
    monkeypatch, use_websearch_peer
):
    """動的 import 不在時でも代入秘密・長大トークン・内部ホスト・Grok 鍵を確実に遮断する。"""
    if not use_websearch_peer:
        monkeypatch.setattr(xcore, "_WEBSEARCH_CHECK_QUERY", None)

    for bad_query in (
        "xai-" + "A1b2_" * 4,
        "sk-" + "aB3_" * 6,
        "AIza" + "0123456789abcdefABCDEF_-012345",
        "api_key=super_secret_val_123",
        "token: my_secret_token_value",
        "secret = hunter2hunter2",
        "password=correcthorsebatterystaple",
        "169.254.169.254/latest/meta-data",
        "api.internal timeout",
        "printer.local error",
        "http://localhost:8080/health",
        "https://example.com/?k=" + "a1b2c3d4" * 6,
        "correct-horse-battery-staple-correct-horse-battery-staple-9",
    ):
        assert xcore.check_query(bad_query) is not None, (use_websearch_peer, bad_query)

    for ok_query in (
        "Claude Code sandbox bubblewrap",
        "https://nvidia.github.io/OpenShell-Research/articles/2026-09-10-learning-formal-methods-agent-policy",
        "python asyncio TaskGroup",
    ):
        assert xcore.check_query(ok_query) is None, (use_websearch_peer, ok_query)
