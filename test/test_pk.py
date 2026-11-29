"""後方互換シム: `.github/workflows/ci.yml` が `test/test_pk.py` を直接名指ししているため維持する。

本体の試験は `test/test_krun.py` にある。`ci.yml`（人手 push 対象）を `test/test_krun.py` へ
更新した後にこのファイルを整理できる。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("_krun_tests_compat", Path(__file__).with_name("test_krun.py"))
assert _spec is not None and _spec.loader is not None
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

for _name in dir(_mod):
    if _name.startswith("test_") or _name == "keep":
        globals()[_name] = getattr(_mod, _name)
