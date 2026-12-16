"""引き継ぎ記録は固定の latest を比較交換し、成功時にのみ採番する。"""

import concurrent.futures
import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))

import handoff  # noqa: E402
import state_store  # noqa: E402


class HandoffTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workdir = Path(temp.name)
        self.path = self.workdir / "handoff.json"

    def create(self, expected=None, **extra):
        payload = {
            "video_kind": "draft",
            "base_hashes": {"script": "abc", "yomi": "def", "assets": None, "notes": "ghi", "video": "jkl"},
            "target_cue_ids": ["a-1"],
            "target_note_ids": ["c:a-1", "n0123456789"],
            "open_notes": [{"id": "c:a-1"}],
            "proposed_notes": [{"id": "n0123456789"}],
            "yomi_candidates": ["ABC"],
            "script_stale": True,
        }
        return handoff.create_handoff(self.workdir, expected=expected, **{**payload, **extra})

    def test_seq_starts_at_one_and_advances_only_after_cas(self):
        self.assertIsNone(handoff.read_handoff(self.workdir))
        first = self.create()
        self.assertEqual((first["seq"], first["prompt"]), (1, "handoff #1 を反映して"))
        self.assertEqual(json.loads(self.path.read_text()), {"schema": 1, "entries": {"latest": first}})
        second = self.create(first, script_stale=False)
        for stale in (None, first):
            with self.assertRaises(state_store.Conflict):
                self.create(stale)
        self.assertEqual(handoff.read_handoff(self.workdir), second)
        third = self.create(second)
        self.assertEqual((third["seq"], third["prompt"]), (3, "handoff #3 を反映して"))
        self.assertEqual(third["target_cue_ids"], ["a-1"])
        self.assertEqual(third["yomi_candidates"], ["ABC"])

    def test_simultaneous_writers_and_guard_cannot_overwrite_latest(self):
        first = self.create()
        start = threading.Barrier(2, timeout=5)

        def create():
            start.wait()
            try:
                return self.create(first)["seq"]
            except state_store.Conflict:
                return None

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: create(), range(2)))
        self.assertCountEqual(results, [2, None])
        second = handoff.read_handoff(self.workdir)

        def deny():
            self.assertTrue(self.path.with_suffix(".json.lock").is_file())
            raise state_store.Conflict(message="台本が更新された")

        with self.assertRaises(state_store.Conflict):
            self.create(second, guard=deny)
        self.assertEqual(handoff.read_handoff(self.workdir), second)

    def test_cli_prints_handoff_or_only_copy_text_without_editing(self):
        first = self.create()
        before = self.path.read_bytes()
        for args in ([], ["--summary"]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(handoff.main(["--workdir", str(self.workdir), *args]), 0)
            self.assertEqual(out.getvalue().strip() if args else json.loads(out.getvalue()),
                             first["prompt"] if args else first)
        self.assertEqual(self.path.read_bytes(), before)

    def test_corrupt_or_invalid_latest_is_not_overwritten(self):
        with self.assertRaises(state_store.Invalid):
            self.create(base_hashes={})
        self.assertFalse(self.path.exists())
        first = self.create()
        self.path.write_text(json.dumps({"schema": 1, "entries": {"latest": {**first, "seq": True}}}))
        before = self.path.read_bytes()
        with self.assertRaises(state_store.Corrupt):
            self.create(first)
        self.assertEqual(self.path.read_bytes(), before)
