"""tachy v2: 3 ティア（fast / checked / strict）対応の PR パイプライン。標準ライブラリのみ（Python 3.11+）。

入口は `scripts/tachy_cli.py`（`tachy.cli.main`）。設計は docs/adr/0048-tachy-v2-tiered-pipeline.md。
このパッケージは旧 gitea_flow / flow_* を import しない（段 4 でそれらを削除できるよう自己完結させる）。
`merge_gate.py` だけは同ディレクトリの純粋判定コアを `gate.py` が無改修で import して使う。
"""
