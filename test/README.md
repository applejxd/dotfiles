# テスト

テストの種類と実行の入口だけを置く。すべてのコマンドは **リポジトリ直下**で実行する。
ハーネスのモード・環境変数・判定の契約は
[テストと検証の仕組み](../docs/spec/testing.md) を参照。

| 種類 | 入口 | 詳細 |
| --- | --- | --- |
| Python のテスト（`test/` とスキル内の `test_exp.py`） | [AGENTS.md の検証表](../AGENTS.md#検証) | [開発ガイド](../docs/spec/development.md#変更の種類ごとの検証) |
| Windows / PowerShell（対話テストを含む） | 下の「Windows / PowerShell」 | [Windows / PowerShell のテスト](../docs/spec/testing.md#windows--powershell-のテスト) |
| 新しい機械での cold start（Docker） | `mise run e2e -- [service] [mode]` | [Docker での cold start 検証](../docs/spec/testing.md#docker-での-cold-start-検証) |
| hook の配備と判定（Docker） | 下の「hook の配備と判定」 | — |
| GitHub Actions | `.github/workflows/ci.yml`、`e2e.yml` | [3 OS の CI](../docs/spec/testing.md#3-os-の-github-actionsciyml-と-ci-gate)、[e2e](../docs/spec/testing.md#github-actions) |

## Windows / PowerShell

```powershell
uv run --with pytest --with pyyaml --no-project pytest test\agents\ -q
uv run --with pytest --with pywinpty --no-project pytest test\test_windows_assets.py test\test_powershell_interactive.py -q
uv run --with pytest --no-project pytest test\test_powershell_functions.py -q   # bash/zsh 相当の関数・TEMP・補完・auto_cd (偉の fzf などを使う)
uv run pre-commit run --all-files
```

## Docker での cold start

```bash
bash test/test.sh [service] [mode]
mise run e2e -- [service] [mode]    # 同じもの
```

## クリーンアップ

`docker compose run --rm` でコンテナは都度破棄される。残るのはイメージのみ。

```bash
docker image prune -f
```
