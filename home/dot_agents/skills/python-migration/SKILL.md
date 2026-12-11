---
name: python-migration
description: "conda / pip で管理した Python プロジェクトを uv（pyproject.toml + uv.lock）と mise（mise.toml による環境変数・CUDA 設定の再現）へ移行する、または PyTorch CUDA 拡張を CUDA 11 から 12 / 13 へ移行してビルド・数値検証まで通す。「environment.yml を uv に」「requirements.txt を pyproject に」「CUDA 13 に上げたい」「CUDA 12 への更新後に拡張がビルドできない」で使う。単発の uv add や、toolkit 更新に無関係な torch の単純更新には使わない。"
---

# Python の依存・CUDA の移行

- **依存と環境を移行**: [uv・mise の手順](references/uv-and-mise.md)。依存と入手元を棚卸しし、`pyproject.toml` と `uv.lock`、`mise.toml` で再現する。互換性を確認する前に旧手順を消さない。CUDA 拡張を含む場合は [torch wheel](references/torch-cuda.md) と [ビルド分離](references/cuda-extensions.md) を確認する。検査は `python3 ~/.agents/skills/python-migration/scripts/verify_migration.py`。
- **CUDA toolkit を移行**: [toolkit の移行手順](references/cuda-toolkit.md)。toolkit・torch wheel・ドライバ・SM の組を決めてから互換性を直す。ビルド記録と `check_cuda_build.py` による由来確認、純 PyTorch 参照実装との数値比較まで行う。import 成功だけでは合格にしない。

Windows では `python3` の代わりに `py -3` または `uv run --no-project python` を使う。

両方行うときは同じ torch / toolkit の組を入力に使い、無断で変えない。GPU やビルド記録の不足は未検証として報告する。
