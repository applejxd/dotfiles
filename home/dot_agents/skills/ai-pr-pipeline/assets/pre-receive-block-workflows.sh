#!/bin/sh
# Gitea サーバ側 pre-receive hook: AI Bot アカウントによるワークフロー・ローカルアクション定義の変更 push を物理拒否する。
# 配置先: <repo>.git/hooks/pre-receive.d/block-workflows (chmod 755)
set -eu

BOT_USER="${AI_PR_BOT_USER:-ai-bot}"
bot_lc=$(printf '%s' "$BOT_USER" | tr '[:upper:]' '[:lower:]')
pusher_lc=$(printf '%s' "${GITEA_PUSHER_NAME:-}" | tr '[:upper:]' '[:lower:]')
if [ "$pusher_lc" != "$bot_lc" ]; then
  exit 0
fi

tmp_list=$(mktemp)
trap 'rm -f "$tmp_list"' EXIT

# NUL 区切りのパス列に .gitea/workflows/・.github/workflows/・.gitea/actions/・.github/actions/ が無いか検査する。
# 一時ファイル経由にして git 側の異常終了を fail-closed で確実に止める。
check_file() {
  if tr '\n' '?' < "$tmp_list" | tr '\0' '\n' | grep -Eiq '^\.(gitea|github)/(workflows|actions)/'; then
    echo "DENIED: ${BOT_USER} cannot push changes to .(gitea|github)/(workflows|actions)/" >&2
    exit 1
  fi
}

ZERO="0000000000000000000000000000000000000000"
while read -r oldrev newrev _refname; do
  if [ "$newrev" = "$ZERO" ]; then
    continue
  fi
  if [ "$oldrev" = "$ZERO" ]; then
    base=""
    for cand in refs/heads/develop refs/heads/main refs/heads/master; do
      if git rev-parse --verify --quiet "$cand" >/dev/null 2>&1; then
        base=$(git merge-base "$cand" "$newrev" 2>/dev/null || true)
        [ -n "$base" ] && break
      fi
    done
    if [ -n "$base" ]; then
      git -c core.quotePath=false diff --no-renames -z --name-only "$base" "$newrev" > "$tmp_list" || exit 1
    else
      # 孤立ブランチは全ファイルツリーを検査する（先頭コミット以外の埋め込みを防ぐ）
      git -c core.quotePath=false ls-tree -r -z --name-only "$newrev" > "$tmp_list" || exit 1
    fi
  else
    git -c core.quotePath=false diff --no-renames -z --name-only "$oldrev" "$newrev" > "$tmp_list" || exit 1
  fi
  check_file
done

exit 0
