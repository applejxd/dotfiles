from __future__ import annotations

import contextlib
import http.client
import http.server
import io
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import review_server  # noqa: E402


TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)
TINY_PNG_ALT = TINY_PNG + b"\x00"


def make_fixture(tmp: Path) -> tuple[Path, Path, Path]:
    deck = {
        "meta": {"title": "テスト発表", "theme": "formal", "aspect_ratio": "16:9"},
        "slides": [
            {"id": "s1", "kind": "title", "title": "表紙", "subtitle": "サブ", "notes": "表紙ノート"},
            {
                "id": "s2",
                "title": "本論スライド",
                "claim": "主張テスト",
                "evidence": ["出典A"],
                "notes": "詳細ノート",
                "blocks": [
                    {"type": "bullets", "items": ["項目1は10件", "項目2は20件"]},
                    {
                        "type": "compare",
                        "columns": [{"label": "左ラベル", "title": "比較見出し", "items": ["差分30件"]}],
                        "caption": "注記40",
                    },
                    {
                        "type": "flow",
                        "steps": [{"step": "01", "title": "手順見出し", "items": ["詳細50件"]}],
                    },
                ],
            },
        ],
    }
    deck_path = tmp / "deck.json"
    deck_path.write_text(json.dumps(deck, ensure_ascii=False), encoding="utf-8")
    rendered = tmp / "rendered"
    rendered.mkdir()
    (rendered / "slide-01.png").write_bytes(TINY_PNG)
    (rendered / "slide-02.png").write_bytes(TINY_PNG)
    state_dir = tmp / ".review"
    return deck_path, rendered, state_dir


class ReviewServerTest(unittest.TestCase):
    def test_store_status_notes_handoff_and_pixel_change_detection(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            deck_path, rendered, state_dir = make_fixture(tmp)
            store = review_server.ReviewStore(deck_path, rendered, state_dir)

            payload = store.build_payload()
            self.assertEqual(payload["meta"]["slide_count"], 2)
            self.assertEqual(payload["meta"]["current_round"], 1)
            self.assertEqual(
                payload["meta"]["counts"],
                {"ok": 0, "pending_verify": 0, "needs_fix": 0, "unreviewed": 2, "changed": 0},
            )
            # bullets(1,10,2,20) + compare(30,40) + flow(01,50) = 8 numeric tokens
            self.assertEqual(payload["slides"][1]["number_count"], 8)
            self.assertGreater(payload["slides"][1]["char_count"], 45)

            # 0 件 handoff は既定で拒否される
            with self.assertRaises(ValueError):
                store.create_handoff(notify=False)

            store.set_status("s1", "ok")
            note = store.add_note("s2", ["数字の定義不明"], "分母が分からない")
            self.assertEqual(note["id"], "n1")
            updated = store.update_note("n1", tags=["独自用語", "主張が曖昧"], body="言い換えてほしい")
            self.assertEqual(updated["tags"], ["独自用語", "主張が曖昧"])
            self.assertEqual(updated["body"], "言い換えてほしい")

            # 型不正な入力は拒否
            with self.assertRaises(ValueError):
                store.add_note("s2", "not-a-list", "x")  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                store.add_note("s2", [], None)  # type: ignore[arg-type]

            handoff = store.create_handoff("全体トーンは良い", notify=False)
            self.assertEqual(handoff["seq"], 1)
            self.assertEqual(handoff["needs_fix_count"], 1)
            self.assertEqual(handoff["open_note_count"], 1)
            self.assertEqual(handoff["open_tag_counts"], {"主張が曖昧": 1, "独自用語": 1})
            self.assertIn("根本原因", handoff["chat_prompt"])
            self.assertNotIn("該当頁を修正・再ビルド", handoff["chat_prompt"])
            self.assertEqual(handoff["before_snapshot_count"], 2)
            self.assertTrue((state_dir / "before" / "id-s2.png").is_file())

            # 同一画素 PNG の mtime だけ変わっても changed=False のまま
            png2 = rendered / "slide-02.png"
            png2.write_bytes(TINY_PNG)
            os.utime(png2, ns=(png2.stat().st_atime_ns + 1_000_000, png2.stat().st_mtime_ns + 1_000_000))
            same_payload = store.build_payload()
            self.assertFalse(same_payload["slides"][1]["changed"])

            # PNG のバイト列が変われば changed=True
            png2.write_bytes(TINY_PNG_ALT)
            changed_payload = store.build_payload()
            self.assertTrue(changed_payload["slides"][1]["changed"])
            self.assertEqual(changed_payload["meta"]["current_round"], 2)
            self.assertIn("/images/before/id-s2.png", changed_payload["slides"][1]["before_image_url"])

            # AI が mark_proposed で確認待ちへ移しても changed=True は保持され、頁は pending_verify へ
            mp = store.mark_proposed({"n1": "用語を標準表現へ統一"})
            self.assertEqual(mp, {"proposed_notes": 1, "archived_removed_notes": 0, "pending_verify_slides": 1})
            prop_payload = store.build_payload()
            self.assertEqual(prop_payload["slides"][1]["status"], "pending_verify")
            self.assertTrue(prop_payload["slides"][1]["changed"])
            self.assertEqual(prop_payload["meta"]["counts"]["pending_verify"], 1)
            self.assertEqual(prop_payload["notes"][0]["resolution"], "用語を標準表現へ統一")

            # 差し戻し (proposed -> open) で頁が自動で needs_fix へ戻る
            store.update_note("n1", state_value="open")
            self.assertEqual(store.build_payload()["slides"][1]["status"], "needs_fix")

            # 再度 proposed に戻し、頁を OK にすると proposed 指摘もまとめて verified へ自動昇格
            store.mark_proposed({"n1": "再修正済み"})
            ok_rec = store.set_status("s2", "ok")
            self.assertEqual(ok_rec["verified_notes"], 1)
            final_payload = store.build_payload()
            self.assertEqual(final_payload["notes"][0]["state"], "verified")
            self.assertIn("OK=2", store.summary_text())

            # verify_all_proposed の一括確認動作
            n2 = store.add_note("s2", ["文字が細かい"], "少し大きく")
            self.assertEqual(n2["round"], 2)
            store.mark_proposed({n2["id"]: "字級を引き上げ"})
            va = store.verify_all_proposed()
            self.assertEqual(va, {"verified_notes": 1, "ok_slides": 1})
            self.assertEqual(store.build_payload()["slides"][1]["status"], "ok")

            # デッキ全体・複数頁横断メモ (__deck__) の追加・handoff・proposed・verified
            gn = store.add_note(review_server.DECK_WIDE_SLIDE_ID, [], "P15 と P16 の並びを揃える")
            self.assertEqual(gn["slide_id"], review_server.DECK_WIDE_SLIDE_ID)
            self.assertEqual(gn["slide_num"], 0)
            self.assertIn("[全体]", store.summary_text())
            g_handoff = store.create_handoff(notify=False)
            self.assertEqual(len(g_handoff["general_notes"]), 1)
            self.assertIn("P15 と P16", g_handoff["general_comment"])
            self.assertIn("全体指摘 1 件", g_handoff["chat_prompt"])
            gmp = store.mark_proposed({gn["id"]: "P15・P16 を統一"})
            self.assertEqual(gmp, {"proposed_notes": 1, "archived_removed_notes": 0, "pending_verify_slides": 0})
            self.assertEqual(store.build_payload()["meta"]["general_note_counts"]["proposed"], 1)

    def test_http_security_headers_origin_host_symlink_and_concurrency(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            deck_path, rendered, state_dir = make_fixture(tmp)
            secret_file = tmp / "outside.png"
            secret_file.write_bytes(TINY_PNG)
            os.symlink(secret_file, rendered / "slide-99.png")

            allowed_proxy = "https://box.example.ts.net:7443"
            store = review_server.ReviewStore(deck_path, rendered, state_dir)
            server = review_server.ThreadingHTTPServer(
                ("127.0.0.1", 0),
                review_server.make_handler(store, allow_origins=(allowed_proxy,)),
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(5)))

            def req(method: str, path: str, body: bytes | None = None, headers: dict | None = None):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    hdrs = {"Host": f"127.0.0.1:{port}"}
                    if headers:
                        hdrs.update(headers)
                    conn.request(method, path, body=body, headers=hdrs)
                    resp = conn.getresponse()
                    raw = resp.read()
                    return resp.status, dict(resp.getheaders()), raw
                finally:
                    conn.close()

            # 正常 GET + セキュリティヘッダ
            st, hdrs, raw = req("GET", "/api/state")
            self.assertEqual(st, 200)
            self.assertEqual(hdrs.get("X-Frame-Options"), "DENY")
            self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(json.loads(raw)["meta"]["slide_count"], 2)

            # 不正 Host・未許可 *.ts.net Origin・Origin 無し POST は 403
            self.assertEqual(req("GET", "/api/state", headers={"Host": "evil.example"})[0], 403)
            self.assertEqual(
                req(
                    "POST",
                    "/api/status",
                    body=b'{"slide_id":"s1","status":"ok"}',
                    headers={"Content-Type": "application/json", "Origin": "https://attacker.ts.net"},
                )[0],
                403,
            )
            self.assertEqual(
                req(
                    "POST",
                    "/api/status",
                    body=b'{"slide_id":"s1","status":"ok"}',
                    headers={"Content-Type": "application/json"},
                )[0],
                403,
            )

            # 明示許可 Origin + 一致 Host は許可、ただし Content-Type 不正は 415
            self.assertEqual(
                req(
                    "POST",
                    "/api/status",
                    body=b'{"slide_id":"s1","status":"ok"}',
                    headers={
                        "Host": "box.example.ts.net:7443",
                        "Origin": allowed_proxy,
                        "Content-Type": "text/plain",
                    },
                )[0],
                415,
            )
            self.assertEqual(
                req(
                    "POST",
                    "/api/status",
                    body=b'{"slide_id":"s1","status":"ok"}',
                    headers={
                        "Host": "box.example.ts.net:7443",
                        "Origin": allowed_proxy,
                        "Content-Type": "application/json",
                    },
                )[0],
                200,
            )

            # 壊れた JSON / 大きすぎる Content-Length / シンボリックリンク PNG / パス越境
            local_post = {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}
            self.assertEqual(req("POST", "/api/status", body=b"{broken", headers=local_post)[0], 400)
            self.assertEqual(req("GET", "/images/current/slide-01.png")[0], 200)
            self.assertEqual(req("GET", "/images/current/slide-99.png")[0], 404)
            self.assertEqual(req("GET", "/images/current/../../deck.json")[0], 404)

            # 並行ノート追加で状態が壊れない
            errors = []

            def worker(idx: int):
                try:
                    code, _, _ = req(
                        "POST",
                        "/api/notes",
                        body=json.dumps({"slide_id": "s2", "tags": ["独自用語"], "body": f"note-{idx}"}).encode(),
                        headers=local_post,
                    )
                    if code != 201:
                        errors.append(code)
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(5)
            self.assertEqual(errors, [])
            st, _, raw = req("GET", "/api/state")
            self.assertEqual(st, 200)
            self.assertEqual(len(json.loads(raw)["notes"]), 6)

    def test_handoff_wake_line_webhook_redirect_and_bad_socket(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            deck_path, rendered, state_dir = make_fixture(tmp)

            # 不正スキーム URL ファイルは起動前検証で拒否
            bad_url = tmp / "bad.url"
            bad_url.write_text("http://example.com/hook\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                review_server.load_webhook_url(bad_url)

            # 1) 正常 webhook + REVIEW_HANDOFF #1 出力
            received = []

            class OkHook(http.server.BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_POST(self):
                    n = int(self.headers.get("Content-Length", "0"))
                    received.append(json.loads(self.rfile.read(n).decode("utf-8")))
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"ok":true}')

            hook = http.server.ThreadingHTTPServer(("127.0.0.1", 0), OkHook)
            ht = threading.Thread(target=hook.serve_forever, daemon=True)
            ht.start()
            self.addCleanup(lambda: (hook.shutdown(), hook.server_close(), ht.join(5)))
            hook_url = f"http://127.0.0.1:{hook.server_address[1]}/secret-token-path"

            store = review_server.ReviewStore(deck_path, rendered, state_dir, webhook_url=hook_url)
            store.add_note("s2", ["主張が曖昧"], "根拠を追加")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                h1 = store.create_handoff()
            self.assertEqual(h1["seq"], 1)
            self.assertTrue(h1["webhook"]["sent"])
            self.assertNotIn("secret-token-path", json.dumps(h1))
            self.assertIn("REVIEW_HANDOFF #1 ", buf.getvalue())
            self.assertEqual(received[0]["seq"], 1)
            self.assertEqual(received[0]["event"], "review_handoff")

            # 2) 302 リダイレクトは追従せず失敗扱い
            class RedirHook(http.server.BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_POST(self):
                    self.send_response(302)
                    self.send_header("Location", "http://example.com/evil")
                    self.end_headers()

            r_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), RedirHook)
            rt = threading.Thread(target=r_srv.serve_forever, daemon=True)
            rt.start()
            self.addCleanup(lambda: (r_srv.shutdown(), r_srv.server_close(), rt.join(5)))
            res_redir = review_server.post_webhook(f"http://127.0.0.1:{r_srv.server_address[1]}/r", {"event": "x"})
            self.assertFalse(res_redir["sent"])
            self.assertEqual(res_redir["status"], 302)

            # 3) 非 HTTP 応答ソケットでも handoff 自体は壊れず返る
            raw_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            raw_sock.bind(("127.0.0.1", 0))
            raw_sock.listen(4)
            bad_port = raw_sock.getsockname()[1]

            def serve_bad():
                try:
                    c, _ = raw_sock.accept()
                    try:
                        c.recv(1024)
                        c.sendall(b"GARBAGE\r\n\r\n")
                    finally:
                        c.close()
                except OSError:
                    pass

            bt = threading.Thread(target=serve_bad, daemon=True)
            bt.start()
            self.addCleanup(lambda: (raw_sock.close(), bt.join(2)))
            store.webhook_url = f"http://127.0.0.1:{bad_port}/bad"
            with contextlib.redirect_stdout(io.StringIO()):
                h2 = store.create_handoff()
            self.assertEqual(h2["seq"], 2)
            self.assertFalse(h2["webhook"]["sent"])


if __name__ == "__main__":
    unittest.main()
