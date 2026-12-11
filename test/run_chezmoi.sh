#!/usr/bin/env bash
set -euo pipefail

# 環境変数
: "${APPLY:=0}"                # 0=dry-run, 1=apply
: "${IS_RASPI:=0}"             # 1 なら Raspberry Pi 扱いを注入する
: "${SOURCE_MODE:=clone}"      # clone=追跡ファイルのみ / mount=作業ツリーそのまま
: "${INCLUDE_DIRTY:=0}"        # clone に未コミットの変更 (追跡ファイル) を載せる
: "${PREPARE_PYTHON:=0}"       # diff の前に run_before_005_python だけ走らせる
: "${APPLY_TIMEOUT:=900}"      # apply 1 回あたりの上限 (秒)。arm64 のエミュレーションでは延ばす
: "${SKIP_INIT:=0}"            # 1 なら init を省く (chezmoi update の経路)
: "${APPLY_TWICE:=0}"          # 1 なら apply を 2 回回して冪等性を見る
: "${BOOTSTRAP:=0}"            # 1 なら bw のスタブで 2 フェーズ bootstrap を検証する
# Docker ハーネスの既定ユーザ (tester) は is-work=true になるため、明示指定が無い限り
# CHEZMOI_NO_SUDO=0 として root 系スクリプト (110_native/121_ubuntu/130_shell 等) も検証対象に含める
export CHEZMOI_NO_SUDO="${CHEZMOI_NO_SUDO:-0}"
# NOTE: 変数名に CHEZMOI_ARGS は使えない。chezmoi 自身が予約しており、
#       `chezmoi cd` のサブシェル等では CHEZMOI_ARGS="chezmoi cd" が
#       export されている。これを diff/apply に渡すと不正な引数になる。
: "${CHEZMOI_TEST_ARGS:=}"     # 追加引数（例: "--include tag=linux --exclude tag=mac"）

# ソースの取り方は 2 通り。SOURCE_MODE で選ぶ。実体の解決は
# $HOME が書けるようになってから (resolve_source) 行う。
#
#   clone (既定): /repo から git clone して **追跡ファイルだけ**を使う。
#     新 PC が実際に受け取るものと同じになる。作業ツリーの汚れ
#     (ローカルの .venv、壊れた symlink、未 add のファイル) を持ち込まないので、
#     「コミットし忘れ」も検出できる。
#   mount: /repo をそのまま使う。未コミットの変更を試したいときに使う。
#
# `chezmoi init` は .chezmoi.toml.tmpl から設定ファイルを再生成するため、
# 設定ファイルに書いた sourceDir は init で失われる（テンプレートに sourceDir が
# 無いので既定値 ~/.local/share/chezmoi に戻ってしまう）。
# そのため全ての chezmoi 呼び出しで --source を明示する。
CHEZMOI_SOURCE=/repo
CZ=(chezmoi --source="$CHEZMOI_SOURCE")

resolve_source() {
    if [ "${SOURCE_MODE}" != "clone" ]; then
        echo "📂 作業ツリーをそのまま使います: $CHEZMOI_SOURCE"
        return 0
    fi
    CHEZMOI_SOURCE="$HOME/src/dotfiles"
    mkdir -p "$(dirname "$CHEZMOI_SOURCE")"
    # ~/.gitconfig は検証対象なので書かない。-c では効かない
    # see docs/spec/testing.md#ソースは既定で-clone-する
    REPO_GITCONFIG=$(mktemp)
    printf '[safe]\n\tdirectory = /repo\n\tdirectory = /repo/.git\n' > "$REPO_GITCONFIG"
    if ! GIT_CONFIG_GLOBAL="$REPO_GITCONFIG" git clone --quiet /repo "$CHEZMOI_SOURCE"; then
        echo "❌ /repo の clone に失敗しました"
        log_result "clone" "FAILED"
        show_summary
    fi
    CZ=(chezmoi --source="$CHEZMOI_SOURCE")
    echo "📥 clone しました (追跡ファイルのみ): $CHEZMOI_SOURCE"
    echo "   commit: $(git -C "$CHEZMOI_SOURCE" rev-parse --short HEAD)"
    log_result "clone" "SUCCESS" "($(git -C "$CHEZMOI_SOURCE" rev-parse --short HEAD))"

    # 未コミットの変更を載せる (追跡ファイルのみ)。
    # コミット前に検証したいときに使う。/repo は読み取り専用なので
    # --no-optional-locks で index を書かせない。
    # 未追跡ファイルは載らない (それを検出するのが clone の目的でもある)。
    if [ "${INCLUDE_DIRTY}" = "1" ]; then
        if ! patch=$(GIT_CONFIG_GLOBAL="$REPO_GITCONFIG" git --no-optional-locks -C /repo diff HEAD); then
            echo "❌ /repo の未コミットの変更を読めませんでした"
            log_result "include-dirty" "FAILED"
            show_summary
        elif [ -z "$patch" ]; then
            echo "📝 未コミットの変更はありません"
        elif printf '%s\n' "$patch" | git -C "$CHEZMOI_SOURCE" apply -; then
            echo "📝 未コミットの変更を載せました (追跡ファイルのみ)"
            log_result "include-dirty" "SUCCESS"
        else
            echo "❌ 未コミットの変更を載せられませんでした"
            log_result "include-dirty" "FAILED"
            show_summary
        fi
    fi
}

# CHEZMOI_TEST_ARGS は空白区切りの追加引数。意図的に分割するので配列に展開する。
read -r -a CHEZMOI_ARG_ARRAY <<< "${CHEZMOI_TEST_ARGS}"

# 実行結果追跡
TEST_RESULTS=()
TEST_STATUS="SUCCESS"

# 結果記録関数
log_result() {
    local step="$1"
    local status="$2"
    local details="${3:-}"
    local timestamp
    timestamp=$(date '+%H:%M:%S')
    TEST_RESULTS+=("[$timestamp] $step: $status $details")
    # 優先度: FAILED > UNDETERMINED > SUCCESS。DEFERRED は後段に判定を委ねるだけ
    if [ "$status" = "FAILED" ] || [ "$status" = "TIMEOUT" ]; then
        TEST_STATUS="FAILED"
    elif [ "$status" = "UNDETERMINED" ] && [ "$TEST_STATUS" = "SUCCESS" ]; then
        TEST_STATUS="UNDETERMINED"
    fi
}

# サマリー表示関数
show_summary() {
    echo
    echo "======================================"
    echo "== TEST EXECUTION SUMMARY =="
    echo "======================================"
    for result in "${TEST_RESULTS[@]}"; do
        echo "$result"
    done
    echo "======================================"
    echo "OVERALL STATUS: $TEST_STATUS"
    echo "======================================"

    if [ "$TEST_STATUS" = "FAILED" ]; then
        exit 1
    elif [ "$TEST_STATUS" = "UNDETERMINED" ]; then
        exit 2
    fi
}

echo "== Environment =="
echo "🗂️  User=$(whoami)"
echo "🏠 HOME=$HOME"
echo "📦 SOURCE_MODE=${SOURCE_MODE}  APPLY=$APPLY  IS_RASPI=$IS_RASPI"
echo "⚙️  CHEZMOI_TEST_ARGS=${CHEZMOI_TEST_ARGS}"
# shellcheck source=/dev/null
echo "🖥️  OS=$(. /etc/os-release && echo "$PRETTY_NAME")  ARCH=$(uname -m)"
echo "⏱️  Started at: $(date)"

# HOMEディレクトリのセットアップ
sudo chown -R "$(whoami):$(id -gn)" "$HOME"
mkdir -p "$HOME/.config/chezmoi" "$HOME/.local/share"

# $HOME が書けるようになったのでソースを確定する (clone はここで走る)
resolve_source

# 方針A: テンプレートベースの初期化を試行
echo "🔧 Setting up chezmoi configuration..."

# 既存の設定を削除
rm -f "$HOME/.config/chezmoi/chezmoi.toml"

# テンプレートが存在するかチェック
if [ -f "${CHEZMOI_SOURCE}/home/.chezmoi.toml.tmpl" ]; then
    echo "📝 Found config template, using template-based initialization"
    # テンプレートを使って設定ファイル生成を試行
    # ★フォールバックを置かない。描画に失敗したら、それが検出したい不具合。
    #   代替 config を書いて続行すると、テンプレート破損を握り潰して
    #   「apply は通った」という偽陰性になる。実際に `*/` でコメントが
    #   壊れた事故がある。see docs/change/closed/0008-raspi-branching.md
    if ! template_content=$(chezmoi execute-template --init --source="$CHEZMOI_SOURCE" \
        < "${CHEZMOI_SOURCE}/home/.chezmoi.toml.tmpl" 2>&1); then
        echo "❌ 設定テンプレートの描画に失敗しました"
        echo "$template_content"
        log_result "config-template" "FAILED" "(.chezmoi.toml.tmpl の描画に失敗)"
        show_summary
    fi
    if [ -z "$template_content" ]; then
        echo "❌ 設定テンプレートの描画結果が空です"
        log_result "config-template" "FAILED" "(描画結果が空)"
        show_summary
    fi
    echo "$template_content" > "$HOME/.config/chezmoi/chezmoi.toml"
    log_result "config-template" "SUCCESS"
    echo "✅ Template-based config generated"
else
    echo "❌ ${CHEZMOI_SOURCE}/home/.chezmoi.toml.tmpl が見つかりません"
    log_result "config-template" "FAILED" "(テンプレートが無い)"
    show_summary
fi

# sourceDir は --source フラグで毎回明示するので、設定ファイル側は保険にとどめる
if ! grep -q "sourceDir" "$HOME/.config/chezmoi/chezmoi.toml"; then
    echo "sourceDir = \"${CHEZMOI_SOURCE}\"" >> "$HOME/.config/chezmoi/chezmoi.toml"
fi

echo "📁 Final chezmoi config:"
cat "$HOME/.config/chezmoi/chezmoi.toml"
chezmoi --version
git --version || true

echo
echo "== chezmoi doctor =="
if "${CZ[@]}" doctor; then
    log_result "doctor" "SUCCESS"
else
    log_result "doctor" "WARNING" "(doctor warnings are not fatal)"
fi

echo
# ★`chezmoi update` の再現では init を通さない。
#   普段の運用は `git pull` + `apply` で、init を呼ばない。実機では
#   その差で [data] が古いまま固定され、分岐が 1 つも発動しなかった。
#   init を必ず走らせるハーネスでは、この系統の不具合を構造的に検出できない。
#   see docs/change/closed/0008-raspi-branching.md
if [ "${SKIP_INIT}" = "1" ]; then
    echo "== chezmoi init をスキップ (chezmoi update の経路を再現) =="
    log_result "init" "SKIPPED" "(update 経路の再現)"
else
    echo "== chezmoi init (using --source=$CHEZMOI_SOURCE) =="
    if "${CZ[@]}" init --force --no-tty --promptDefaults </dev/null; then
        log_result "init" "SUCCESS"
        echo "✅ Chezmoi initialized successfully"
    else
        log_result "init" "FAILED"
        echo "❌ Chezmoi initialization failed"
        show_summary
    fi
fi

# Raspberry Pi 扱いの注入。init の後に冪等に適用する
# （.chezmoi.toml.tmpl は既存 [data] を温存するため、2 回目の init 後は既に
#   is_raspi = true が入っていることがある。重複追記で TOML 構文エラーにしない）。
# ★コンテナはホストのカーネルを共有するので、is-raspi の自動判定
#   (kernel.osrelease / /proc/device-tree/model) は原理的に再現できない。
#   分岐の「帰結」を見たいので、データ上書きで判定だけ与える。
#   判定ロジックそのものの検証は test/test_raspi_detection.py が担う。
inject_is_raspi() {
    local cfg="$HOME/.config/chezmoi/chezmoi.toml" injected
    # [data] 節の存在を確かめ、未設定のときだけ [data] 直下へ挿入する
    # （既存 [data] にサブテーブル [data.xxx] があっても末尾追記で飲み込まれない）。
    if [ "$(grep -c '^\[data\]' "$cfg")" -ne 1 ]; then
        echo "❌ [data] 節が 1 つではないので is_raspi を注入できません"
        log_result "inject-is-raspi" "FAILED" "([data] 節が 1 つではない)"
        show_summary
    fi
    if ! grep -Eq '^[[:space:]]*is_raspi[[:space:]]*=' "$cfg"; then
        local tmp_cfg="${cfg}.tmp"
        awk '
            /^\[data\][[:space:]]*$/ {
                print
                print "    is_raspi = true"
                next
            }
            { print }
        ' "$cfg" > "$tmp_cfg" && mv "$tmp_cfg" "$cfg"
    fi
    # 注入が効いたかを実際に評価して確かめる (挿入位置の前提が崩れたら落とす)
    injected=$(chezmoi --source="$CHEZMOI_SOURCE" execute-template \
        '{{ includeTemplate "is-raspi" . }}' 2>&1) || injected="<failed>"
    if [ "$injected" != "true" ]; then
        echo "❌ is_raspi の注入が効いていません (got: ${injected})"
        log_result "inject-is-raspi" "FAILED" "(got: ${injected})"
        show_summary
    fi
    log_result "inject-is-raspi" "SUCCESS" "(Raspberry Pi 扱いで検証する)"
    echo "🍓 Raspberry Pi 扱いを注入しました"
}

if [ "${IS_RASPI}" = "1" ]; then
    inject_is_raspi
fi

echo
echo "== source resolution check =="
# init が設定を書き換えても --source が効いているかを確認する。
# ここが壊れると diff/apply が「差分なし」に見えてテストが偽陽性になる。
resolved_source=$("${CZ[@]}" source-path 2>&1) || resolved_source=""
echo "source-path = ${resolved_source:-<failed>}"
case "$resolved_source" in
    "$CHEZMOI_SOURCE"|"$CHEZMOI_SOURCE"/*)
        log_result "source-check" "SUCCESS" "($resolved_source)"
        ;;
    *)
        log_result "source-check" "FAILED" "(expected under ${CHEZMOI_SOURCE}, got: ${resolved_source:-<failed>})"
        echo "❌ source dir is not ${CHEZMOI_SOURCE} — diff/apply results would be meaningless"
        show_summary
        ;;
esac

# dryrun / place はスクリプトを走らせないので、modify script 用の Python を
# 実際の apply と同じ順序 (run_before_ が先) でここだけ用意する。
# see docs/spec/testing.md#使い方
if [ "${PREPARE_PYTHON}" = "1" ]; then
    echo
    echo "== run_before_005_python (modify script 用の Python) =="
    shim="$HOME/.local/bin/chezmoi-python3"
    if ! prepare_script=$("${CZ[@]}" execute-template \
            < "$("${CZ[@]}" source-path)/.chezmoiscripts/000_unix/run_before_005_python.sh.tmpl"); then
        log_result "prepare-python" "FAILED" "(005 の描画に失敗)"
        show_summary
    fi
    if ! bash -c "$prepare_script"; then
        log_result "prepare-python" "FAILED" "(005 が非 0 で終了)"
        show_summary
    fi
    if [ -x "$shim" ]; then
        log_result "prepare-python" "SUCCESS" "($(readlink "$shim"))"
    else
        # 005 は取得に失敗しても apply を止めない契約なので、ここで判定する
        log_result "prepare-python" "UNDETERMINED" "(Python を用意できず。回線を確認)"
        show_summary
    fi
fi

echo
echo "== chezmoi diff (dry-run) =="
echo "Checking which files will be modified..."
# chezmoi diff は差分の有無に関わらず正常終了は 0。非 0 はエラーなので失敗扱いにする。
# stderr も取り込む (捨てるとテンプレートエラーを見逃す)。
set +e
diff_output=$("${CZ[@]}" diff "${CHEZMOI_ARG_ARRAY[@]}" 2>&1)
diff_exit_code=$?
set -e

if [ "$diff_exit_code" -ne 0 ]; then
    echo "❌ chezmoi diff failed (exit code: $diff_exit_code)"
    echo "$diff_output"
    # ★apply モードでは diff の失敗で止めない。
    #   cold start では modify スクリプトが要る python3 などがまだ無く、
    #   それを用意するのは run_before_ スクリプト側。diff はスクリプトを
    #   走らせないので、素の機械では diff が先に落ちるのが正常な姿になる。
    #   ここで止めると apply に一度も到達できない。
    if [ "${APPLY}" = "1" ]; then
        log_result "diff" "DEFERRED" "(exit code: $diff_exit_code / apply で判定する)"
        echo "⏭️  apply モードなので続行します (diff は判定材料にしない)"
    else
        log_result "diff" "FAILED" "(exit code: $diff_exit_code)"
        show_summary
    fi
fi

# ファイル数をカウントして表示
# NOTE: `... | head -5` のように途中で打ち切るパイプは上流に SIGPIPE を返し、
#       `set -o pipefail` により失敗扱いになってスクリプトが中断する。
#       配列に読み込んでから bash のスライスで絞る。
mapfile -t diff_files < <(grep "^diff --git" <<< "$diff_output" \
    | sed 's/^diff --git a\//  - /; s/ b\/.*//')
file_count=${#diff_files[@]}

# 失敗した diff の件数は判定材料にならない (途中で止まっているため)。
# 上で DEFERRED を記録済みなので、ここでは二重に記録しない。
if [ "$diff_exit_code" -ne 0 ]; then
    echo "📊 (diff は途中で失敗したので件数は参考値: ${file_count})"
elif [ "$file_count" -gt 0 ]; then
    echo "📊 Found differences in $file_count files"
    echo "First few files to be modified:"
    printf '%s\n' "${diff_files[@]:0:5}"
    if [ "$file_count" -gt 5 ]; then
        echo "  ... and $((file_count - 5)) more files"
    fi
    log_result "diff" "SUCCESS" "($file_count files differ)"
else
    echo "No differences found"
    log_result "diff" "SUCCESS" "(no differences)"
fi
echo

# 2 フェーズ bootstrap の検証。Bitwarden は bw のスタブ (/opt/bw-stub/bw) で置き換える。
# see docs/spec/testing.md#bootstrap-モード
BW_STUB_DIR=/opt/bw-stub
BW_FILES=(".config/git/user" ".config/sops/age/keys.txt")

run_bootstrap_phases() {
    local f missing="" leaked="" calls residual residual_code
    export BW_STUB_LOG=/tmp/bw-stub.log

    # Bitwarden を使うファイルは個人用 (applejxd) でしか展開しない
    if [ "$(whoami)" != "applejxd" ]; then
        log_result "bootstrap-phase1" "FAILED" "(ユーザが $(whoami)。CONTAINER_USER=applejxd で回す)"
        return 0
    fi
    echo
    echo "== bootstrap フェーズ 1 の確認 (bw の login 前は秘密のファイルを作らない) =="
    for f in "${BW_FILES[@]}"; do
        [ -e "$HOME/$f" ] && leaked="$leaked $f"
    done
    if [ -n "$leaked" ]; then
        log_result "bootstrap-phase1" "FAILED" "(login 前に作られている:$leaked)"
    else
        log_result "bootstrap-phase1" "SUCCESS" "(秘密のファイルは未展開)"
    fi

    echo
    echo "== bootstrap フェーズ 2 (bw login 済みをスタブで再現して init + apply) =="
    : > "$BW_STUB_LOG"
    if ! PATH="$BW_STUB_DIR:$PATH" BW_SESSION=bw-stub-session "${CZ[@]}" init --force; then
        log_result "bootstrap-phase2" "FAILED" "(init に失敗)"
        return 0
    fi
    if [ "${IS_RASPI}" = "1" ]; then
        inject_is_raspi
    fi
    local apply_ok=1
    if ! PATH="$BW_STUB_DIR:$PATH" BW_SESSION=bw-stub-session \
        timeout "${APPLY_TIMEOUT}" "${CZ[@]}" apply --keep-going "${CHEZMOI_ARG_ARRAY[@]}"; then
        # --keep-going なので、スクリプトが落ちてもファイルは展開されている。中身は見る
        apply_ok=0
    fi
    grep -q 'name = bw-stub-user' "$HOME/.config/git/user" 2>/dev/null || missing="$missing git/user:name"
    grep -q 'email = bw-stub@example.invalid' "$HOME/.config/git/user" 2>/dev/null || missing="$missing git/user:email"
    grep -q 'bw-stub: dummy age identity' "$HOME/.config/sops/age/keys.txt" 2>/dev/null || missing="$missing keys.txt"
    echo "bw の呼び出し:"
    sed 's/^/  bw /' "$BW_STUB_LOG"
    if [ -n "$missing" ]; then
        log_result "bootstrap-phase2" "FAILED" "(スタブの値が入っていない:$missing)"
    elif [ "$apply_ok" = 0 ]; then
        log_result "bootstrap-phase2" "FAILED" "(ファイルは展開されたが apply に失敗)"
    else
        log_result "bootstrap-phase2" "SUCCESS" "(bw を $(wc -l < "$BW_STUB_LOG") 回呼んで展開)"
    fi

    echo
    echo "== bootstrap フェーズ 3 (セッション無しで再 apply。Bitwarden を引き直さない) =="
    : > "$BW_STUB_LOG"
    if ! PATH="$BW_STUB_DIR:$PATH" timeout "${APPLY_TIMEOUT}" \
        "${CZ[@]}" apply --keep-going "${CHEZMOI_ARG_ARRAY[@]}"; then
        log_result "bootstrap-phase3" "FAILED" "(apply に失敗)"
        return 0
    fi
    set +e
    residual=$(PATH="$BW_STUB_DIR:$PATH" "${CZ[@]}" diff --exclude scripts "${CHEZMOI_ARG_ARRAY[@]}" 2>&1)
    residual_code=$?
    set -e
    calls=$(wc -l < "$BW_STUB_LOG")
    if [ "$residual_code" -ne 0 ]; then
        log_result "bootstrap-phase3" "FAILED" "(diff が失敗: $residual_code)"
    elif grep -q '^diff --git' <<< "$residual"; then
        log_result "bootstrap-phase3" "FAILED" "($(grep -c '^diff --git' <<< "$residual") 件の差分が残る)"
    elif [ "$calls" -ne 0 ]; then
        sed 's/^/  bw /' "$BW_STUB_LOG"
        log_result "bootstrap-phase3" "FAILED" "(セッション無しで bw を $calls 回呼んだ)"
    else
        log_result "bootstrap-phase3" "SUCCESS" "(差分なし / bw を呼ばない)"
    fi
}

if [ "${APPLY}" = "1" ]; then
  echo
  echo "== chezmoi apply (keep-going, verbose) =="
  echo "Note: This may take several minutes due to package installations..."
  echo "Progress will be shown in real-time below:"
  echo "----------------------------------------"

  # 重い処理や外部取得が走る場合はここで発火
  # プログレス表示のため、リアルタイムでアウトプットを表示
  if timeout "${APPLY_TIMEOUT}" "${CZ[@]}" apply --keep-going -v "${CHEZMOI_ARG_ARRAY[@]}"; then
      echo "----------------------------------------"
      echo "✅ Apply completed successfully!"
      log_result "apply" "SUCCESS"
  else
      exit_code=$?
      echo "----------------------------------------"
      # ★容量枯渇は「リポジトリの不具合」ではなく環境の限界。
      #   tmpfs の上限に当たっただけで FAILED にすると、判定の意味が濁る。
      home_use=$(df -P "$HOME" 2>/dev/null | awk 'NR==2 {gsub(/%/,"",$5); print $5}')
      if [ -n "${home_use:-}" ] && [ "$home_use" -ge 95 ]; then
          echo "💾 \$HOME の使用率が ${home_use}% です。容量不足の可能性が高い"
          echo "   compose.yaml の tmpfs size を増やして再実行してください"
          log_result "apply" "UNDETERMINED" "(\$HOME 使用率 ${home_use}% / 容量不足)"
      elif [ $exit_code -eq 124 ]; then
          echo "⏰ Apply timed out after ${APPLY_TIMEOUT} seconds"
          log_result "apply" "UNDETERMINED" "(${APPLY_TIMEOUT} 秒で打ち切り)"
      else
          echo "❌ Apply failed with exit code: $exit_code"
          log_result "apply" "FAILED" "(apply command failed with exit code: $exit_code)"
      fi
  fi

  # 2 回目の apply。冪等性 (再実行で無駄な作業や差分が出ないこと) を見る。
  # run_once_ の履歴が効いているか、run_after_ が毎回書き戻して差分を
  # 作っていないかがここで出る。
  if [ "${APPLY_TWICE}" = "1" ]; then
      echo
      echo "== chezmoi apply (2 回目 / 冪等性の確認) =="
      if timeout "${APPLY_TIMEOUT}" "${CZ[@]}" apply --keep-going -v "${CHEZMOI_ARG_ARRAY[@]}"; then
          log_result "apply-2nd" "SUCCESS"
      else
          second_code=$?
          if [ $second_code -eq 124 ]; then
              log_result "apply-2nd" "UNDETERMINED" "(${APPLY_TIMEOUT} 秒で打ち切り)"
          else
              log_result "apply-2nd" "FAILED" "(exit code: $second_code)"
          fi
      fi

      echo
      echo "== 残差分の確認 (apply 後に diff が空であること) =="
      # 毎回走るスクリプト (run_before_005 など) は常に差分に出るので除く。
      # スクリプトの成否は apply の終了コードで見ている
      set +e
      residual=$("${CZ[@]}" diff --exclude scripts "${CHEZMOI_ARG_ARRAY[@]}" 2>&1)
      residual_code=$?
      set -e
      mapfile -t residual_list < <(grep "^diff --git" <<< "$residual" \
          | sed 's/^diff --git a\//  - /; s/ b\/.*//')
      residual_files=${#residual_list[@]}
      if [ "$residual_code" -ne 0 ]; then
          log_result "residual-diff" "UNDETERMINED" "(diff が失敗: $residual_code)"
      elif [ "$residual_files" -eq 0 ]; then
          log_result "residual-diff" "SUCCESS" "(差分なし)"
      else
          echo "⚠️  apply 後にも差分が残っています ($residual_files 件)"
          printf '%s\n' "${residual_list[@]:0:10}"
          log_result "residual-diff" "FAILED" "($residual_files 件の差分が残る)"
      fi
  fi

  if [ "${BOOTSTRAP}" = "1" ]; then
      run_bootstrap_phases
  fi

  echo
  echo "== Re-run doctor after apply =="
  if "${CZ[@]}" doctor; then
      log_result "post-apply-doctor" "SUCCESS"
  else
      log_result "post-apply-doctor" "WARNING" "(doctor warnings are not fatal)"
  fi
else
  echo
  echo "== Skip apply (set APPLY=1 to enable) =="
  log_result "apply" "SKIPPED"
fi

# 最終サマリー表示
show_summary
