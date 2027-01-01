#!/usr/bin/env bash
# ============================================================
# AONEXIS — 唯一のエントリースクリプト
#
#   ./deck.sh              状態を自動判定 → 不足があればセットアップ → 起動
#   ./deck.sh service      systemd ユーザーサービスとして登録・起動（OS 起動時に自動起動）
#   ./deck.sh stop         サービス停止
#   ./deck.sh status       サービス状態表示
#   ./deck.sh admin <名前> 管理者ユーザー作成
#   ./deck.sh passwd <名前> ログインパスワードを変更
#   ./deck.sh reset-totp <名前>   二要素認証を解除（ロックアウト復旧用。--all で全員）
#   ./deck.sh database <status|postgresql|sqlite>  本体DBの確認・安全な切替
#   ./deck.sh backup [出力先]      DB/設定/ユニットをバックアップ
#   ./deck.sh restore <ファイル>   バックアップから復元
#   ./deck.sh enable-desktop      この PC のリモートデスクトップを有効化（既定=ヘッドレス）
#                                 --active で現在のログインセッション共有
#   ./deck.sh disable-desktop     リモートデスクトップを無効化
#   ./deck.sh test         バックエンドテスト実行
#   ./deck.sh e2e [spec]   本番とは別の検証用インスタンスを起こして画面の E2E を実行
#   ./deck.sh tests run [--suite backend|e2e|all] [--timeout 分] [-- 試験の引数]  囲い（scope）・上限・ポート・掃除つきで流して台帳へ記録（sweep|report|suites|failures|triage|quarantine|fixed|status|gate もある。`--base` は main を流す）
#   ./deck.sh test-catalog テストの目録 docs/test-catalog.md を作り直す（手書きの説明は残る。venv は作らない）
#   ./deck.sh tests catalog|dupes|orphans|coverage 試験の目録（目的・評価・対象）の一覧・重複の候補・対象の消えた試験・機能との対応
#   ./deck.sh bench search [--entry …] [--type …] [--save 名前] [--compare 名前] [--gold FILE] [--list]  検索の評価の物差し。全部の検索の入口を同じ問い・同じ指標で測る（本番の実データを読むだけ・書かない。結果は ~/ControlDeck-評価/bench/）
#   ./deck.sh node-agent package [--version X] [--dev] [--release [--notes F] [--dry-run]]  ノードの代理のパッケージ（tar.gz・SHA256SUMS・署名）を ControlDeckNode（別のリポジトリ。手元の写しは CONTROLDECK_NODE_REPO・既定 /data1tb/ControlDeck/ControlDeckNode）の dist/node-agent へ作る。--dev は開発用（版に dev の印・署名なし・dist/node-agent-dev）。--release は ControlDeckNode の Release v<版> へ添える（署名ありだけ）。ControlDeckNode の README.md
#   ./deck.sh node list|<名前> status|diag|wake|suspend|poweroff|reboot [--force]|logs [--source S] [--lines N]|deploy [--version X] [--dev]|rollback|models [list|add|remove|load|unload] [--json]  ペア済みの推論ノード（代理）を遠隔で操作する（任意のシェルは無い。約束は ControlDeckNode の CONTRACT.md）
#   ./deck.sh work machines | run [--on auto|here|<機械>] [--spread one|many] [仕事の名前…] | run -- <コマンド> | status [id]  呼んだフォルダのプロジェクトの試験やコマンドを、この機械とほかの機械の箱へ配って動かす（仕事と支度は .controldeck/work.json。docs/distributed-work.md）
#   ./deck.sh simbench list|show <id>|judge <id> <出力の JSON>|push [--dry-run]  シミュレーション検証用ベンチマークの一覧・表示・合否の判定（verified だけが合否に入る）・Noesis（分野 engineering）へ送る（何度送っても同じ・概念へ結ぶ。docs/PLAN-sim-knowledge.md）
#   ./deck.sh devctx eval [--show]|show "<依頼>"  開発の文脈（依頼に近い第二の脳の知識・検証の基準）の物差し。tests/fixtures/dev_context_cases.json の問いで再現・精度・普通の依頼の空・時間を測る（本番を読むだけ）
#   ./deck.sh simrefs list|push [--dry-run] [--repo owner/repo]  参照の実装の索引（選んだ箇所 backend/app/simbench/refs.yaml）を Noesis（分野 software・種類 code_ref）へ送る。写しは /data2tb/archives/sim-refs（読むだけ）
#   ./deck.sh ocw plan|push [--source tudelft|mit] [--course slug]… [--from-tier 1|2|3] [--limit-courses N] [--jobs N] [--ocr [--ocr-device gpu|cpu] [--ocr-max-docs N]] [--full] [--dry-run]  大学の公開講座の写し（/data2tb/archives/tudelft-ocw・mit-ocw・読むだけ）を Noesis（分野 engineering・種類 lecture・区分 public・手元の LLM だけ）へ段の順に送る。--ocr は文字の取れない PDF を手元の VLM で読んで入れる（既定は切）。plan は送らずに数える（docs/PLAN-sim-knowledge.md「S3 の道具」）
#   ./deck.sh model-share install|start|stop|status|serve|list|hash <パス…>|hash --import <ファイル>  モデルのフォルダの読み取り専用の共有（設定 model_share・既定は止まっている。認証なし・接続元は allowed_peers）。hash は sha256 を低い優先度（nice・ionice）で計算してキャッシュへ（--import は sha256sum 形式の写しを取り込む）
#   ./deck.sh opencode-cleanup [--dry-run] [--all-stale]  使い終わった Nexarch の OpenCode 設定フォルダ（MCP の鍵入り）を消す
#   ./deck.sh route-map   情報の伝達ルートの地図 docs/ROUTE-MAP.md と Mac 版 docs/ROUTE-MAP-MACOS.md を backend/app/route_map.py・route_map_macos.py から作り直す（手で編集しない）
#   ./deck.sh route-check [--only <線の id>] [--tests] [--record]  （Mac だけ）使い捨ての AONEXIS と偽の相手で伝達ルートを実際に動かして確かめる。--record で証拠を残す（後で route-map）
#   ./deck.sh feature-map  機能の地図 docs/FEATURE-MAP.md を backend/app/feature_map.py とコードから作り直す（手で編集しない。--check でずれの検査）
#   ./deck.sh access-gate-migrate [--apply]  既存の特許の画面の文書へ「自分の案件・アイデア」の印を付ける（既定は件数の表示だけ。冪等）
#   ./deck.sh route-verify  ルートマップの妥当性検証（地図がコードの実際と合っているか。既知の不合格は route_verify.KNOWN_GAPS。新しい不合格で終了コード 1）
#   ./deck.sh git-setup  生成物の docs（目録・ルートマップ・機能マップ）のぶつかりを自動で解く git の合流の設定を登録する（clone・worktree ごとに 1 回）
#   ./deck.sh release-check  Release の前に、新しい版のコードで更新の確認が本物の GitHub に対して通るかを読むだけで試す（失敗したら Release しない）
#   ./deck.sh os-scope [--base <ref>] [--notes <ファイル>]  変更を共通・Linux・Mac に分けて出す／Release ノートに両方の OS があるか検査する
#   ./deck.sh dev-check [--base <ref>] [--full] [--skip-visual]  開発の関門（完了の前に。差分に応じた検査・合否は終了コード）
#   ./deck.sh pitfalls ingest [--days 35] [--github] [--dry-run] | hint <誤りの文> [--file F] | rate   つまずきの台帳（関門・試験・訂正の出来事を指紋つきで Noesis へ送る・既知の直し方を引く・再発率）
#   ./deck.sh dev-metrics [--weeks 8] [--json] [--no-github] [--no-save] | record <仕事の ID> <correction|user_edit> [メモ]  開発の物差し（関門の不合格・1 回で通った割合・マージ後の直し・指紋の再発）を週ごとに出す（源は読むだけ・結果は data_dir/dev-metrics/ へ。--no-save で保存しない）
#   ./deck.sh ui-review <png...> [--spec 説明]  画面の撮影を、画像を読めるローカルのモデルに見せて見た目の問題を返させる
#   ./deck.sh knowledge search "<問い>" [--field 欄] [--collection 名] [--limit N] [--consumer cloud|local|human] [--json]  手元の Knowledge（と Noesis）を串刺し検索の同じ関数で引く（1 行 1 件。HTTP を経ない）
#   ./deck.sh atlas backfill [--collection 名[,名]] [--kind book] [--dry-run]  既存の文書を技術の体系（Atlas）の台帳へ積む（選別から通す・済んだ段は版で飛ばす）
#   ./deck.sh atlas status [--json]  台帳（状態）と 1 冊ごとの測定（段ごとの時間・LLM の呼び出し数・文字数・項目の数・A で落ちた数・B の印）
#   ./deck.sh knowledge-migrate [--apply] 旧 RAG・ResearchDataHub のデータを統合ナレッジへ取り込む（既定は計画の表示だけ）
#   ./deck.sh knowledge-rebuild [--apply] ナレッジの作り直し（AI の回答の区別・埋め込み・PDF の取り込み直し。既定は計画の表示）
#   ./deck.sh knowledge-storage ...  ナレッジの保存先・保存対象・バックアップ（status|add-target|place|backup|verify|restore-to|relocate|move-db）
#   ./deck.sh knowledge-chat-autosave [--list|--apply]  会話コレクションに溜まった自動登録の文書を数える（既定 dry-run）・--apply でごみ箱へ
#   ./deck.sh knowledge-import COLLECTION PATH [--format ndjson|csv] [--apply]  ナレッジを一括取り込む（既定は計画の表示だけ）
#   ./deck.sh knowledge-export COLLECTION PATH [--format ndjson|csv] [--force]  ナレッジを一括書き出す（1 文書ずつ）
#   ./deck.sh wiki-concepts build|stats|push [--dry-run]  jawiki のダンプから概念の辞書（技術・自然科学）を作り、Noesis へ送る（計画 §14。push は宛先の明示が要る）
#   ./deck.sh approval ... L2 の承認を依頼する（request|list）。利用者はホーム画面で承認・却下
#   ./deck.sh change-class 変更の危険度の区分（L0/L1/L2、docs/POLICY-autonomous-development.md）
#   ./deck.sh sandbox ...  開発用の軽量サンドボックス（new|list|status|shell|exec|opencode|mirror-start|mirror-stop|allow-load|destroy）。箱は pod の中で、本番へは LLM の中継だけ届く
#   ./deck.sh searxng [update]    SearXNG を直接導入し管理アプリ登録（検索時に自動起動）
#   ./deck.sh rustxng             RustXNG（版固定）を直接導入し管理アプリ登録（使うかは設定で選ぶ）
#   ./deck.sh guard <status|off|on>  番人（ゲーム中は AONEXIS を落とす）の様子・手で「使わない」・元に戻す
#   ./deck.sh update-prepare    明示的なControlDeck本体更新の依存導入・UIビルド（内部用）
#   ./deck.sh feature <status|install|update|enable|disable|uninstall> [feature-id]
#                                オプション機能を明示的に管理（通常起動では自動導入しない）
#   ./deck.sh plugin <list|validate|install|enable|disable|uninstall> [manifest|ID]
#                                宣言型plugin manifestを検証・管理
#   ./deck.sh addon list|show|run|mcp  Add-on の道具を端末・Claude Code・Codex から使う（ほかの機械で動く物も）
#   ./deck.sh ext lint <manifest> Add-on v1/v2 manifestを静的検証
#
# 初回でも 2 回目以降でも同じように実行するだけでよい。
# 不足要素（venv / Node 依存 / フロントエンドビルド / 設定 / linger / 管理者）は
# スクリプト側が検出して自動的に整える。
# ============================================================
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="$REPO_ROOT/.venv"
PYTHON_BIN="${PYTHON_BIN:-$([ -x "$VENV/bin/python" ] && echo "$VENV/bin/python" || echo python3)}"      # 環境を先に作ってある機械（SteamOS）では、OS の版を問わない
SERVICE=control-deck-web
DATABASE_ENV="$REPO_ROOT/config/database.env"

info() { echo -e "\033[36m[deck]\033[0m $*"; }
warn() { echo -e "\033[33m[deck] 警告:\033[0m $*" >&2; }
die()  { echo -e "\033[31m[deck] エラー:\033[0m $*" >&2; exit 1; }

# ---------- 個別チェック（すべて冪等） ----------

check_root() {
  [ "$(id -u)" -ne 0 ] || die "root で実行しないでください（docs/security-model.md 参照）"
}

# apt パッケージを導入する。パスワード不要 sudo → そのまま、対話端末 → sudo を対話実行、
# どちらも不可なら失敗を返す（呼び出し側が案内を出す）。
apt_install() {
  command -v apt-get >/dev/null || return 1
  if sudo -n true 2>/dev/null; then
    sudo -n apt-get update -qq && sudo -n apt-get install -y -qq "$@"
  elif [ -t 0 ]; then
    info "不足パッケージを導入します: $*（sudo パスワードを求められる場合があります）"
    sudo apt-get update -qq && sudo apt-get install -y -qq "$@"
  else
    return 1
  fi
}

check_python() {
  if ! command -v "$PYTHON_BIN" >/dev/null; then
    apt_install python3 python3-venv || die "python3 が見つかりません: sudo apt install python3 python3-venv"
  fi
  "$PYTHON_BIN" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
    || die "Python 3.11 以上が必要です（現在: $($PYTHON_BIN --version)）。Ubuntu 24.04 以降を推奨します"
}

# 本番の置き場（systemd の上書き設定 *.conf の WorkingDirectory。無ければ空＝初回の導入では守りを効かせない）。
# 2026-11-29: 作業場所（git worktree）で ./deck.sh（既定は start）や dev-check を流すと、venv・node_modules が無いため
# PyPI・npm から取得し、さらに start が本番の起動設定（systemd の unit）をその作業場所へ書き換えた（作業場所を消すと
# 本番の起動前の検査が失敗する状態になった）。本番以外の置き場では、取得と起動設定の書き換えをしない。
production_root() {
  local conf wd out=""
  for conf in "$HOME/.config/systemd/user/$SERVICE.service.d/"*.conf; do
    [ -f "$conf" ] || continue
    wd="$(sed -n 's/^WorkingDirectory=//p' "$conf" | tail -1)"
    [ -n "$wd" ] && out="${wd%/backend}"
  done
  echo "$out"
}

# $1: 何をしようとしたか。本番の置き場でなければ止める（CONTROL_DECK_ALLOW_FETCH=1 で明示したときだけ通す）
require_production_root() {
  local prod; prod="$(production_root)"
  [ -z "$prod" ] && return 0
  [ "$REPO_ROOT" = "$prod" ] && return 0
  [ "${CONTROL_DECK_ALLOW_FETCH:-0}" = 1 ] && return 0
  die "$1 は本番の置き場（$prod）でだけ自動で行います。作業場所では既存のものを symlink してください（ln -s /data1tb/ControlDeck/runtime-lifecycle/.venv .venv・ln -s <既存の>/frontend/node_modules frontend/node_modules）。外部から取得してよいと利用者が認めたときだけ CONTROL_DECK_ALLOW_FETCH=1 で実行します"
}

ensure_venv() {
  if [ ! -x "$VENV/bin/python" ]; then
    require_production_root "Python の仮想環境の作成と依存の取得"
    info "Python 仮想環境を構築しています (.venv) ..."
    if ! "$PYTHON_BIN" -m venv "$VENV" 2>/dev/null; then
      rm -rf "$VENV"
      apt_install python3-venv || die "venv 作成失敗: sudo apt install python3-venv"
      "$PYTHON_BIN" -m venv "$VENV" || die "venv 作成失敗: sudo apt install python3-venv"
    fi
  fi
  local req="$REPO_ROOT/backend/requirements.txt"
  local stamp="$VENV/.req-stamp"
  local current
  current="$(sha256sum "$req" | cut -d' ' -f1)"
  if [ ! -f "$stamp" ] || [ "$(cat "$stamp")" != "$current" ]; then
    require_production_root "Python の依存の取得（pip install）"
    info "Python 依存をインストールしています ..."
    "$VENV/bin/pip" install --quiet --upgrade pip
    "$VENV/bin/pip" install --quiet -r "$req"
    echo "$current" > "$stamp"
  fi
}

# 既存の Python だけを探す（venv を作らず、PyPI へも取りに行かない）。開発の道具（test-catalog・dev-check）用。
# 順番: この作業ツリーの .venv → CONTROL_DECK_SOURCE_VENV → 元のリポジトリ（git の共通ディレクトリの親）の .venv。
existing_python() {
  local candidate common
  for candidate in "$VENV" "${CONTROL_DECK_SOURCE_VENV:-}"; do
    if [ -n "$candidate" ] && [ -x "$candidate/bin/python" ]; then
      echo "$candidate/bin/python"; return 0
    fi
  done
  common="$(git -C "$REPO_ROOT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
  if [ -n "$common" ] && [ -x "$(dirname "$common")/.venv/bin/python" ]; then
    echo "$(dirname "$common")/.venv/bin/python"; return 0
  fi
  return 1
}

run_dev_tool() {
  local py
  py="$(existing_python)" || die "既存の Python 環境（.venv）が見つかりません。CONTROL_DECK_SOURCE_VENV に元のリポジトリの .venv を指定してください（この命令は venv を作らず PyPI へも取りに行きません）"
  cd "$REPO_ROOT/backend"
  exec "$py" -m "$@"
}

# 導入してある AONEXIS の Python と設定を使う。Linux はこの置き場の .venv、Mac は install.sh の導入先（OS の python3 は古い。ここでは作らない）
ensure_installed() {
  check_root
  if [ "$(uname -s)" != Darwin ]; then check_python; ensure_venv; return; fi
  . "$REPO_ROOT/scripts/lib_paths.sh"
  [ -x "$VENV/bin/python" ] || die "AONEXIS の導入先が見つかりません: ${CONTROL_DECK_ROOT}（別の場所なら CONTROL_DECK_ROOT で指定してください）"
  [ -f "$CONFIG" ] || die "設定がありません: $CONFIG"
}

load_database_env() {
  [ -e "$DATABASE_ENV" ] || return 0
  local database_url
  if ! database_url="$(cd "$REPO_ROOT/backend" && "$VENV/bin/python" - "$DATABASE_ENV" <<'PY'
import sys
from pathlib import Path
from app.database.runtime import read_database_env
value = read_database_env(Path(sys.argv[1]), required=True)
if value:
    print(value)
PY
)"; then
    die "config/database.envが安全要件を満たしません（通常file、実行user所有、mode 0600、固定1行）"
  fi
  export CONTROL_DECK_DB_URL="$database_url"
}

# frontend の build に要る node の最小の版（vite 5 が 18 以上）。
NODE_MIN_MAJOR=18

node_major() {
  command -v node >/dev/null || { echo 0; return; }
  node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0
}

# node と npm を用意する（初期設定・更新の両方から呼ぶ）。無ければ apt で入れ、古ければ理由を出して止める。
ensure_node() {
  if ! command -v npm >/dev/null || [ "$(node_major)" -lt "$NODE_MIN_MAJOR" ]; then
    info "Node.js と npm を導入します（frontend のビルドに使います）"
    apt_install nodejs npm || true
  fi
  command -v npm >/dev/null \
    || die "frontend のビルドに Node.js（npm）が必要です: sudo apt install nodejs npm"
  local major; major="$(node_major)"
  if [ "$major" -lt "$NODE_MIN_MAJOR" ]; then
    die "Node.js $major は古すぎます（$NODE_MIN_MAJOR 以上が必要）。NodeSource などで新しい版を入れてください: https://github.com/nodesource/distributions"
  fi
}

# package-lock.json が変わっていたら lock どおりに入れ直す（依存を足した版へ更新したときに build が落ちないように）。
ensure_frontend_deps() {
  local lock="$REPO_ROOT/frontend/package-lock.json"
  local stamp="$REPO_ROOT/frontend/node_modules/.deck-lock-stamp"
  local current=""
  [ -f "$lock" ] && current="$(sha256sum "$lock" | cut -d' ' -f1)"
  if [ ! -d "$REPO_ROOT/frontend/node_modules" ] || [ ! -f "$stamp" ] || [ "$(cat "$stamp")" != "$current" ]; then
    require_production_root "フロントエンドの依存の取得（npm）"
    info "フロントエンド依存をインストールしています ..."
    if [ -n "$current" ]; then
      (cd "$REPO_ROOT/frontend" && npm ci --silent --no-fund --no-audit) || die "フロントエンド依存の導入に失敗しました"
    else
      (cd "$REPO_ROOT/frontend" && npm install --silent --no-fund --no-audit) || die "フロントエンド依存の導入に失敗しました"
    fi
    echo "$current" > "$stamp"
  fi
}

ensure_frontend() {
  local dist="$REPO_ROOT/frontend/dist/index.html"
  local need_build=0
  if [ ! -f "$dist" ]; then
    need_build=1
  elif [ -n "$(find "$REPO_ROOT/frontend/src" "$REPO_ROOT/frontend/package.json" "$REPO_ROOT/frontend/package-lock.json" \
               -newer "$dist" -print -quit 2>/dev/null)" ]; then
    need_build=1
  fi
  if [ "$need_build" -eq 1 ]; then
    ensure_node
    ensure_frontend_deps
    info "フロントエンドをビルドしています ..."
    (cd "$REPO_ROOT/frontend" && npm run build --silent)
  fi
}

ensure_config() {
  if [ ! -f "$REPO_ROOT/config/config.yaml" ]; then
    mkdir -p "$REPO_ROOT/config"
    cp "$REPO_ROOT/config/config.example.yaml" "$REPO_ROOT/config/config.yaml"
    info "config/config.yaml を作成しました（初期値: 127.0.0.1:8765）"
  fi
}

ensure_linger() {
  command -v loginctl >/dev/null || return 0
  if ! loginctl show-user "$USER" --property=Linger 2>/dev/null | grep -q "Linger=yes"; then
    info "SSH 切断後もアプリを継続実行するため linger を有効化します ..."
    loginctl enable-linger "$USER" || warn "linger を設定できませんでした"
  fi
}

ensure_admin() {
  local count
  local initialize="1"
  if service_installed && systemctl --user is-active --quiet "$SERVICE" 2>/dev/null; then
    # 稼働中の旧serviceと並行して新revisionを適用しない。migrationはrestart後の
    # lifespan開始時に一本化し、ここでは安定tableのraw countだけを読む。
    initialize="0"
  fi
  count="$(cd "$REPO_ROOT/backend" && CONTROL_DECK_INITIALIZE_DB="$initialize" "$VENV/bin/python" -c "
import os
from sqlalchemy import inspect, text
from app.bootstrap import init_db
from app.database import engine
if os.environ.get('CONTROL_DECK_INITIALIZE_DB') == '1':
    init_db()
if 'users' not in inspect(engine).get_table_names():
    print(0)
else:
    with engine.connect() as connection:
        print(connection.execute(text('SELECT COUNT(*) FROM users')).scalar_one())" 2>/dev/null || echo "?")"
  if [ "$count" = "0" ]; then
    if [ -t 0 ]; then
      info "ユーザーが存在しません。管理者を作成します。"
      read -rp "管理者ユーザー名: " admin_name
      (cd "$REPO_ROOT/backend" && "$VENV/bin/python" -m app.cli create-admin "$admin_name")
    else
      warn "ユーザーが存在しません。後で './deck.sh admin <名前>' で管理者を作成してください"
    fi
  fi
}

check_tmux() {
  command -v tmux >/dev/null \
    || warn "tmux が未インストールです。Web ターミナルのセッション永続化には 'sudo apt install tmux' を推奨します"
}

# apt パッケージを可能なら自動導入（パスワード不要 sudo のときのみ。無理なら案内）
ensure_apt_packages() {
  local missing=()
  command -v tmux >/dev/null || missing+=(tmux)
  command -v git >/dev/null || missing+=(git)
  command -v gh >/dev/null || missing+=(gh)   # GitHub 管理（非公開リポジトリのログイン）用
  command -v tesseract >/dev/null || missing+=(tesseract-ocr tesseract-ocr-jpn)
  # リモートデスクトップ関連（config で有効時のみ導入を試みる）
  if grep -qsE '^[[:space:]]*enabled:[[:space:]]*true' "$REPO_ROOT/config/config.yaml" 2>/dev/null \
     && grep -qs 'remote_desktop' "$REPO_ROOT/config/config.yaml" 2>/dev/null; then
    command -v guacd >/dev/null || missing+=(guacd)
    # ヘッドレス（xrdp）を設定済みなら、セッション用 XFCE も揃える
    if command -v xrdp >/dev/null && ! command -v xfce4-session >/dev/null; then
      missing+=(xfce4 xfce4-goodies dbus-x11)
    fi
  fi
  [ ${#missing[@]} -eq 0 ] && return 0
  info "システムパッケージを導入しています: ${missing[*]}"
  if ! apt_install "${missing[@]}"; then
    warn "以下のワークフロー用パッケージが未導入です（任意）: ${missing[*]}"
    warn "  導入するには: sudo apt install ${missing[*]}"
  fi
}

# Playwright のブラウザ本体（OCR/ブラウザ操作ノード用、~/.cache へ。sudo 不要）
ensure_playwright_browser() {
  local stamp="$VENV/.playwright-py-stamp"
  [ -f "$stamp" ] && return 0
  if "$VENV/bin/python" -c "import playwright" 2>/dev/null; then
    info "Playwright ブラウザ（Chromium）を導入しています ..."
    # 本体の Python の playwright 専用の置き場（E2E の ms-playwright・MCP の置き場と分ける。playwright install は
    # 自分の版が知らないブラウザを消すので、共有すると互いを壊す。2026-11-23）
    local py_browsers; py_browsers="$(deck_data_dir)/cache/ms-playwright-py"
    mkdir -p "$py_browsers" 2>/dev/null || true
    if PLAYWRIGHT_BROWSERS_PATH="$py_browsers" "$VENV/bin/python" -m playwright install chromium >/dev/null 2>&1; then
      touch "$stamp"
    else
      warn "Playwright ブラウザの導入に失敗しました。ブラウザ操作ノードは利用できません"
    fi
  fi
}

# 貸す専用の形（server.form: lend）か。画面・端末の道具・特権 helper を使わないので、Node.js も sudo も要らない（docs/design-one-code.md）
lends() {
  [ "$(cd "$REPO_ROOT/backend" && "$VENV/bin/python" -c 'from app.parts import lends; print(lends())' 2>/dev/null)" = True ]
}

ensure_ready() {
  check_root
  check_python
  ensure_venv
  load_database_env
  ensure_config
  if lends; then ensure_linger; ensure_admin; return; fi
  ensure_frontend
  ensure_linger
  ensure_admin
  ensure_apt_packages
  ensure_playwright_browser
}

service_installed() {
  # pipefail + grep -qではsystemctlがSIGPIPE(141)となり登録済みを誤判定する。
  systemctl --user cat "$SERVICE.service" >/dev/null 2>&1
}

# data_dir の軽量解決。scripts/lib_paths.sh の resolve_data_dir と同じ値を返すが、
# あちらは venv の python を使うため venv 構築前（= 依存導入前）には使えない。
# ここは config.yaml を直接読むので bootstrap の最初から使える。
deck_data_dir() {
  local cfg="$REPO_ROOT/config/config.yaml" dd=""
  if [ -f "$cfg" ]; then
    dd="$(sed -n 's/^data_dir:[[:space:]]*//p' "$cfg" | head -1 | tr -d '"'\'' ')"
  fi
  [ -n "$dd" ] || dd="$HOME/.local/share/control-deck"
  case "$dd" in "~"*) dd="$HOME${dd#\~}" ;; esac
  printf '%s\n' "$dd"
}

# data_dir を載せているファイルシステムのマウントポイント。
# 別ドライブへ移設した構成で、マウント前に起動して空の data_dir を作るのを防ぐガードに使う。
# 既定（data_dir が / 上）では "/" になり、ガードは常に成功する。
data_mount() {
  findmnt -no TARGET --target "$(deck_data_dir)" 2>/dev/null | head -1 || echo /
}

# pip / npm / Playwright のキャッシュを data_dir 配下へ寄せる。
# data_dir を大容量ドライブへ向けている構成で、これらだけが system ドライブに
# 数 GB 単位で残るのを防ぐ。~/.profile は非ログインシェルで読まれず、
# ~/.config/environment.d は systemd unit にしか効かないため、
# 実際に導入を走らせるこのスクリプト自身が指定するのが確実。
# 利用者が明示的に設定している場合はそれを尊重する（上書きしない）。
export_cache_paths() {
  local cache; cache="$(deck_data_dir)/cache"
  export PIP_CACHE_DIR="${PIP_CACHE_DIR:-$cache/pip}"
  export UV_CACHE_DIR="${UV_CACHE_DIR:-$cache/uv}"
  export npm_config_cache="${npm_config_cache:-$cache/npm}"
  export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$cache/ms-playwright}"
  export HF_HOME="${HF_HOME:-$cache/huggingface}"
  mkdir -p "$PIP_CACHE_DIR" "$UV_CACHE_DIR" "$npm_config_cache" \
           "$PLAYWRIGHT_BROWSERS_PATH" "$HF_HOME" 2>/dev/null || true
}

guarded() {
  [ "$(cd "$REPO_ROOT/backend" && "$VENV/bin/python" -c 'from app.config import get_config; print(get_config().guard.enabled)' 2>/dev/null)" = True ]
}

install_web_unit() {
  local prod; prod="$(production_root)"
  if [ -n "$prod" ] && [ "$REPO_ROOT" != "$prod" ]; then
    die "本番の起動設定（$SERVICE.service）は本番の置き場（$prod）からだけ書き換えます。作業場所で start・service を実行しないでください（検証は ./deck.sh e2e の検証用インスタンスで）"
  fi
  local unit_dir="$HOME/.config/systemd/user"
  local unit_tmp mount_point
  mkdir -p "$unit_dir"
  mount_point="$(data_mount)"
  [ -n "$mount_point" ] || mount_point=/
  unit_tmp="$(mktemp "$unit_dir/.control-deck-web.service.XXXXXX")"
  sed -e "s|@REPO_ROOT@|$REPO_ROOT|g" \
      -e "s|@DATA_MOUNT@|$mount_point|g" \
      "$REPO_ROOT/deploy/systemd/control-deck-web.service.in" > "$unit_tmp"
  if guarded; then                             # 番人（guard/）から起こす。起動の前の検査も番人がする（AONEXIS が壊れても番人は動く）
    sed -i -e '/^ExecStartPre=.*validate-env-file/d' \
        -e "s|^ExecStart=.*|ExecStart=$VENV/bin/python -I $REPO_ROOT/guard/aonexis_guard.py run|" "$unit_tmp"
  fi
  chmod 0644 "$unit_tmp"
  mv "$unit_tmp" "$unit_dir/$SERVICE.service"
  systemctl --user daemon-reload
}

install_hw_helper() {
  local helper_src="$REPO_ROOT/helper/control-deck-hw-helper.py"
  local sudoers_src="$REPO_ROOT/deploy/sudoers/control-deck-hw-helper.in"
  local sudoers_tmp
  local catalog_tmp
  local install_user
  install_user="$(id -un)"
  [[ "$install_user" =~ ^[A-Za-z_][A-Za-z0-9_-]*[$]?$ ]] || {
    warn "sudoersへ安全に登録できないユーザー名です"
    return 1
  }
  sudoers_tmp="$(mktemp)"
  catalog_tmp="$(mktemp)"
  sed "s|@USER@|$install_user|g" "$sudoers_src" > "$sudoers_tmp"
  if ! (cd "$REPO_ROOT/backend" && "$VENV/bin/python" -m app.applications.system_services --render-config) > "$catalog_tmp"; then
    rm -f "$sudoers_tmp" "$catalog_tmp"
    warn "system service catalogを生成できませんでした"
    return 1
  fi
  chmod 0440 "$sudoers_tmp"
  chmod 0644 "$catalog_tmp"
  if ! sudo -n true 2>/dev/null; then
    info "特権helperの初回登録にsudo認証が必要です"
    if ! sudo -v; then
      rm -f "$sudoers_tmp" "$catalog_tmp"
      warn "特権helperを登録できませんでした"
      return 1
    fi
  fi
  sudo install -d -m 0755 /usr/local/libexec
  sudo install -d -o root -g root -m 0755 /etc/control-deck
  sudo install -o root -g root -m 0755 "$helper_src" /usr/local/libexec/control-deck-hw-helper
  sudo install -o root -g root -m 0644 "$catalog_tmp" /etc/control-deck/system-services.json
  sudo visudo -cf "$sudoers_tmp" >/dev/null
  sudo install -o root -g root -m 0440 "$sudoers_tmp" /etc/sudoers.d/control-deck-hw-helper
  rm -f "$sudoers_tmp" "$catalog_tmp"
  info "特権helperとsystem service allowlistを登録しました"
}

# ---------- コマンド ----------

cmd_start() {
  ensure_ready
  if service_installed && systemctl --user is-enabled --quiet "$SERVICE" 2>/dev/null; then
    info "サービスが登録済みのため再起動して反映します"
    install_web_unit
    systemctl --user restart "$SERVICE"
    sleep 2
    systemctl --user --no-pager --lines=3 status "$SERVICE" || true
    info "URL: http://127.0.0.1:8765"
  else
    info "フォアグラウンドで起動します（サービス化するには ./deck.sh service）"
    cd "$REPO_ROOT/backend"
    exec "$VENV/bin/python" -m app.server
  fi
}

cmd_service() {
  ensure_ready
  lends || install_hw_helper || true
  install_web_unit
  systemctl --user enable --now "$SERVICE.service"
  # 既にactiveの場合も、更新したbackend/frontend/unitを確実に反映する。
  systemctl --user restart "$SERVICE.service"
  sleep 1
  systemctl --user --no-pager --lines=3 status "$SERVICE" || true
  info "登録完了。OS 起動時に自動起動します。URL: http://127.0.0.1:8765"
}

cmd_stop() {
  systemctl --user stop "$SERVICE" 2>/dev/null && info "停止しました" || warn "サービスは動作していません"
}

cmd_status() {
  if service_installed; then
    systemctl --user --no-pager status "$SERVICE" || true
  else
    info "サービス未登録（./deck.sh service で登録できます）"
    pgrep -af "uvicorn app.main:app" || info "フォアグラウンドプロセスもありません"
  fi
}

cmd_admin() {
  [ $# -ge 1 ] || die "使用方法: ./deck.sh admin <ユーザー名>"
  ensure_installed
  cd "$REPO_ROOT/backend"
  exec "$VENV/bin/python" -m app.cli create-admin "$1"
}

cmd_passwd() {
  [ $# -ge 1 ] || die "使用方法: ./deck.sh passwd <ユーザー名>"
  ensure_installed
  cd "$REPO_ROOT/backend"
  exec "$VENV/bin/python" -m app.cli reset-password "$1"
}

cmd_reset_totp() {
  [ $# -ge 1 ] || die "使用方法: ./deck.sh reset-totp <ユーザー名>|--all"
  ensure_installed
  cd "$REPO_ROOT/backend"
  exec "$VENV/bin/python" -m app.cli reset-totp "$1"
}

restart_after_database_change() {
  if ! service_installed; then
    info "DB設定を保存しました。次回 ./deck.sh 起動時に適用します"
    return 0
  fi
  install_web_unit
  if ! systemctl --user restart "$SERVICE.service" || ! systemctl --user is-active --quiet "$SERVICE.service"; then
    return 1
  fi
  sleep 2
  systemctl --user is-active --quiet "$SERVICE.service"
}

cmd_database() {
  local action="${1:-status}"
  check_root; check_python; ensure_venv; ensure_config
  case "$action" in
    status)
      load_database_env
      (cd "$REPO_ROOT/backend" && "$VENV/bin/python" -m app.database.cli status) \
        || die "DBへ接続できません（credentialは表示しません）"
      ;;
    postgresql)
      local candidate="${CONTROL_DECK_POSTGRES_URL:-}"
      local previous=""
      local had_previous=0
      local env_tmp
      local current_backend
      if ! command -v pg_dump >/dev/null || ! command -v pg_restore >/dev/null; then
        apt_install postgresql-client \
          || die "PostgreSQL backup／restore用にpostgresql-clientが必要です: sudo apt install postgresql-client"
      fi
      if [ -z "$candidate" ]; then
        [ -t 0 ] || die "対話端末でURLを入力するか、CONTROL_DECK_POSTGRES_URLを設定してください"
        read -rsp "PostgreSQL URL: " candidate; echo
      fi
      if [ -e "$DATABASE_ENV" ]; then
        (cd "$REPO_ROOT/backend" && "$VENV/bin/python" -m app.database.cli validate-env-file "$DATABASE_ENV") \
          || die "既存config/database.envが安全要件を満たしません"
      fi
      (cd "$REPO_ROOT/backend" && CONTROL_DECK_CANDIDATE_DB_URL="$candidate" \
        "$VENV/bin/python" -m app.database.cli check-candidate) \
        || die "PostgreSQLへ接続できません。DB、権限、URLを確認してください"
      # 現行SQLiteは切替前に整合backupを作る。PostgreSQL間の移行は自動実行しない。
      load_database_env
      current_backend="$(cd "$REPO_ROOT/backend" && "$VENV/bin/python" -c 'from app.config import db_url; from app.database.runtime import validate_database_url; print(validate_database_url(db_url()).get_backend_name())')"
      if [ "$current_backend" = "sqlite" ] && [ -f "$(cd "$REPO_ROOT/backend" && "$VENV/bin/python" -c 'from app.config import data_dir; print(data_dir() / "control-deck.db")')" ]; then
        info "切替前のSQLite backupを作成します"
        bash "$REPO_ROOT/scripts/backup.sh" "$REPO_ROOT/backups"
      fi
      if [ -f "$DATABASE_ENV" ]; then
        previous="$(mktemp)"
        cp "$DATABASE_ENV" "$previous"
        chmod 0600 "$previous"
        had_previous=1
      elif [ -n "${CONTROL_DECK_DB_URL:-}" ]; then
        previous="$(mktemp)"
        chmod 0600 "$previous"
        if ! (cd "$REPO_ROOT/backend" && "$VENV/bin/python" - "$previous" <<'PY'
import os
import sys
from pathlib import Path
from app.database.runtime import normalized_database_url
value = normalized_database_url(os.environ["CONTROL_DECK_DB_URL"])
Path(sys.argv[1]).write_text(f"CONTROL_DECK_DB_URL={value}\n", encoding="utf-8")
PY
        ); then
          rm -f "$previous"
          die "現在のDB設定を安全に退避できませんでした"
        fi
        had_previous=1
      fi
      mkdir -p "$REPO_ROOT/config"
      env_tmp="$(mktemp "$REPO_ROOT/config/.database.env.XXXXXX")"
      chmod 0600 "$env_tmp"
      if ! (cd "$REPO_ROOT/backend" && CONTROL_DECK_CANDIDATE_DB_URL="$candidate" "$VENV/bin/python" - "$env_tmp" <<'PY'
import os
import sys
from pathlib import Path
from app.database.runtime import normalized_database_url
value = normalized_database_url(os.environ["CONTROL_DECK_CANDIDATE_DB_URL"])
Path(sys.argv[1]).write_text(f"CONTROL_DECK_DB_URL={value}\n", encoding="utf-8")
PY
      ); then
        rm -f "$env_tmp"
        [ -z "$previous" ] || rm -f "$previous"
        die "PostgreSQL設定を安全に保存できませんでした"
      fi
      mv "$env_tmp" "$DATABASE_ENV"
      chmod 0600 "$DATABASE_ENV"
      if ! restart_after_database_change; then
        warn "PostgreSQL適用に失敗したため直前のDB設定へ戻します"
        if [ "$had_previous" -eq 1 ]; then cp "$previous" "$DATABASE_ENV"; else rm -f "$DATABASE_ENV"; fi
        [ -z "$previous" ] || rm -f "$previous"
        restart_after_database_change || true
        die "PostgreSQL migration／起動に失敗しました"
      fi
      [ -z "$previous" ] || rm -f "$previous"
      unset CONTROL_DECK_POSTGRES_URL candidate
      info "PostgreSQLへ切り替えました。既存SQLite dataは自動移送していません"
      ;;
    sqlite)
      if [ ! -f "$DATABASE_ENV" ]; then
        info "既に既定SQLiteを使用しています"
        return 0
      fi
      (cd "$REPO_ROOT/backend" && "$VENV/bin/python" -m app.database.cli validate-env-file "$DATABASE_ENV") \
        || die "既存config/database.envが安全要件を満たしません"
      local disabled="$REPO_ROOT/config/database.env.disabled-$(date +%Y%m%d-%H%M%S)"
      mv "$DATABASE_ENV" "$disabled"
      chmod 0600 "$disabled"
      unset CONTROL_DECK_DB_URL
      if ! restart_after_database_change; then
        mv "$disabled" "$DATABASE_ENV"
        restart_after_database_change || true
        die "SQLiteへの復帰に失敗したためPostgreSQL設定を戻しました"
      fi
      info "既定SQLiteへ切り替えました。以前のPostgreSQL設定はmode 0600で退避しました"
      ;;
    *) die "使用方法: ./deck.sh database <status|postgresql|sqlite>" ;;
  esac
}

# `deck.sh test` は backend/ へ cd してから pytest を呼ぶ。そのため `backend/tests/x.py` と書くと
# 「file or directory not found」（終了コード 4）になる。担い手もリーダーも書きがちな形なので、
# 引数の先頭の `backend/`（`./backend/` も）は外して渡す（`-k` などのフラグ・他の引数は触らない）。
# 根拠: 2026-11-29 本番のチーム t28316bd5 の仕事 #2（docs/ISSUES.md）。
cmd_test() {
  check_root; check_python; ensure_venv
  cd "$REPO_ROOT/backend"
  local args=() a
  for a in "$@"; do
    case "$a" in
      ./backend/*) a="${a#./backend/}" ;;
      backend/*) a="${a#backend/}" ;;
    esac
    args+=("$a")
  done
  exec "$VENV/bin/python" -m pytest -q ${args[@]+"${args[@]}"}
}

# 画面の E2E を、本番とは別の検証用インスタンスで走らせる。
#
# これまでの E2E は既定で本番（8765）へ繋いでいた。利用者の設定を変える spec（権限・
# パスワード・TOTP）を本番へ当てるのは危険で、AI が画面を確かめる用途にも使えなかった。
# ここでは一時ディレクトリに data を作り、別ポートで AONEXIS を起こし、使い捨ての
# 管理者で入って spec を流し、終わったら片付ける。ファン制御・通知・LLM の
# 管理など機械全体に効く処理は CONTROL_DECK_ISOLATED=1 で起動しない。
cmd_e2e() {
  check_root; check_python; ensure_venv
  command -v npx >/dev/null || die "npx が必要です"
  export_cache_paths
  # E2E のブラウザが足りないときは、勝手に入れず止める（外部から取得するので、入れるのは利用者のボタン操作だけ）
  (cd "$REPO_ROOT/backend" && env -u CONTROL_DECK_CONFIG "$VENV/bin/python" -m app.features.playwright_browsers \
    e2e-check "$(deck_data_dir)" "$PLAYWRIGHT_BROWSERS_PATH") || die "E2E のブラウザを導入してから、もう一度実行してください"
  # dist が無い・src（または index.html・設定）が dist より新しいときだけ組み直す（古い画面で試験しない）
  if [ ! -f "$REPO_ROOT/frontend/dist/index.html" ] || [ -n "$(find "$REPO_ROOT/frontend/src" "$REPO_ROOT/frontend/index.html" "$REPO_ROOT/frontend/vite.config.ts" -newer "$REPO_ROOT/frontend/dist/index.html" -print -quit 2>/dev/null)" ]; then
    (cd "$REPO_ROOT/frontend" && npm run build) || die "frontend のビルドに失敗しました"
  fi
  # ポート: 指定（CONTROL_DECK_E2E_PORT。./deck.sh tests run は空きを割り当てて渡す）があればそれ、無ければ 18765、使用中なら空きを自動で取る
  local port="${CONTROL_DECK_E2E_PORT:-}"
  if [ -z "$port" ]; then
    port="$("$VENV/bin/python" -c 'import socket
s = socket.socket()
try:
    s.bind(("127.0.0.1", 18765)); print(18765)
except OSError:
    s2 = socket.socket(); s2.bind(("127.0.0.1", 0)); print(s2.getsockname()[1])')"
  elif curl -fsS -o /dev/null "http://127.0.0.1:$port/api/v1/health" 2>/dev/null; then
    die "ポート $port は使用中です（指定した CONTROL_DECK_E2E_PORT を変えるか外してください。外せば空きを自動で選びます）"
  fi
  # trap は関数を抜けた後に走るので local にしない（set -u で未定義になる）。
  E2E_WORK="$(mktemp -d "${TMPDIR:-/tmp}/control-deck-e2e.XXXXXX")"; E2E_PID=""; E2E_FAKE_PID=""
  local work="$E2E_WORK"
  chmod 700 "$work"
  cat > "$work/config.yaml" <<YAML
server:
  host: 127.0.0.1
  port: $port
data_dir: $work/data
testharness_store: $work/testharness-store
codedev_dir: $work/CodeDEV
git_apps_dir: $work/apps
# 検証用インスタンスは機械の tmux を本番と共有し、本番のセッションも上限に数えられる。端末の spec が新しく作れるよう広げる（2026-12-01）
terminal:
  max_sessions: 100
YAML
  # PC はデータディスクのマウント根から選べる。Mac にはその根が無いので、ファイルを選ぶ spec のために作業場所を許す
  if [ "$(uname -s)" = Darwin ]; then printf 'files:\n  allowed_roots: ["%s"]\n' "$REPO_ROOT" >> "$work/config.yaml"; fi
  local password; password="$("$VENV/bin/python" -c 'import secrets; print(secrets.token_urlsafe(18))')"
  cleanup_e2e() {
    if [ -n "${E2E_PID:-}" ]; then kill "$E2E_PID" 2>/dev/null; wait "$E2E_PID" 2>/dev/null || true; fi
    if [ -n "${E2E_FAKE_PID:-}" ]; then kill -9 "$E2E_FAKE_PID" 2>/dev/null; wait "$E2E_FAKE_PID" 2>/dev/null || true; fi  # 状態を持たない偽サービスは、接続が残っても確実に落とす
    [ -n "${E2E_WORK:-}" ] && rm -rf "$E2E_WORK"
    E2E_PID=""; E2E_FAKE_PID=""; E2E_WORK=""
  }
  trap cleanup_e2e EXIT INT TERM
  # exec で subshell を server そのものに置き換える。そうしないと kill が subshell にしか
  # 届かず、server が残ってポートを持ったままになる。
  (
    cd "$REPO_ROOT/backend"
    # 試験の台帳の見本は、test-ledger の spec を流すときだけ入れる（ほかの spec のホームの「要対応」を増やさない）
    seed_ledger=0; case "$*" in *test-ledger*) seed_ledger=1 ;; esac
    exec env -u CONTROL_DECK_DB_URL CONTROL_DECK_CONFIG="$work/config.yaml" CONTROL_DECK_ISOLATED=1 CONTROL_DECK_SEED_TEST_LEDGER="$seed_ledger" \
      "$VENV/bin/python" -m app.server >"$work/server.log" 2>&1
  ) &
  E2E_PID=$!
  local pid="$E2E_PID" waited=0
  until curl -fsS -o /dev/null "http://127.0.0.1:$port/api/v1/health" 2>/dev/null; do
    sleep 1; waited=$((waited + 1))
    if [ "$waited" -ge 60 ] || ! kill -0 "$pid" 2>/dev/null; then
      tail -20 "$work/server.log" >&2
      die "検証用インスタンスが起動しませんでした"
    fi
  done
  (cd "$REPO_ROOT/backend" && printf '%s\n' "$password" | \
    env -u CONTROL_DECK_DB_URL CONTROL_DECK_CONFIG="$work/config.yaml" CONTROL_DECK_ISOLATED=1 \
    "$VENV/bin/python" -m app.cli create-admin e2e-admin --password-stdin >/dev/null) || die "検証用の管理者を作れませんでした"
  info "検証用インスタンス: http://127.0.0.1:$port（終了時に片付けます）"
  # Add-on v2 の試験用の偽サービス。9130 は本番の MediaForge が使うので、空きポートで起こす。
  local fake_port; fake_port="$("$VENV/bin/python" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"
  (cd "$REPO_ROOT/tools/fake-addon" && exec env FAKE_ADDON_PORT="$fake_port" "$VENV/bin/python" run.py >"$work/fake-addon.log" 2>&1) &
  E2E_FAKE_PID=$!
  local fake_waited=0
  until curl -fsS -o /dev/null "http://127.0.0.1:$fake_port/health" 2>/dev/null; do
    sleep 1; fake_waited=$((fake_waited + 1))
    if [ "$fake_waited" -ge 20 ] || ! kill -0 "$E2E_FAKE_PID" 2>/dev/null; then
      tail -10 "$work/fake-addon.log" >&2; die "Add-on の偽サービスが起動しませんでした"
    fi
  done
  local status=0
  (cd "$REPO_ROOT/frontend" && \
    CONTROL_DECK_E2E_FAKE_ADDON_URL="http://127.0.0.1:$fake_port" \
    CONTROL_DECK_E2E_DATA_DIR="$work/data" \
    CONTROL_DECK_E2E_URL="http://127.0.0.1:$port" CONTROL_DECK_E2E_USER=e2e-admin CONTROL_DECK_E2E_PASSWORD="$password" \
    npx playwright test "$@") || status=$?
  if [ "$status" -ne 0 ]; then
    info "失敗した spec の trace と画面写真: frontend/test-results/、一覧: frontend/playwright-report/"
    # サーバーの記録は後始末で消えるので、例外だけ残す。2026-12-26: 1 回だけ出た 500 の原因が、記録ごと消えて追えなかった
    if grep -q 'Traceback (most recent' "$work/server.log"; then
      mkdir -p "$REPO_ROOT/frontend/test-results"
      grep -A60 'Traceback (most recent' "$work/server.log" | tail -400 > "$REPO_ROOT/frontend/test-results/server-errors.log"
      info "検証用インスタンスで例外が $(grep -c 'Traceback (most recent' "$work/server.log") 件: frontend/test-results/server-errors.log"
    fi
  fi
  return "$status"
}

# 開発用の軽量サンドボックス。本番の AONEXIS には触れず、箱の中で直してミラーで確かめる。
# 詳細は backend/app/maintenance/sandbox.py と docs/PLAN-opencode-dev-environment.md。
cmd_sandbox() {
  check_root; check_python; ensure_venv
  command -v podman >/dev/null || die "podman が必要です"
  cd "$REPO_ROOT/backend"
  exec "$VENV/bin/python" -m app.maintenance.sandbox "$@"
}

cmd_approval() {
  ensure_installed
  cd "$REPO_ROOT/backend"
  exec "$VENV/bin/python" -m app.maintenance.approvals "$@"
}

# テスト管理ハーネス（囲い・時間の上限・ポートの自動の割り当て・残り物の掃除・結果の台帳）。道具は tools/testharness/（標準ライブラリだけ・
# AONEXIS に依存しない）で、流し方は testharness.toml の suite（backend・e2e）。run|sweep|report|suites。docs/design-test-harness.md。
cmd_tests() {
  check_root
  local py
  py="$(existing_python)" || die "既存の Python 環境（.venv）が見つかりません。CONTROL_DECK_SOURCE_VENV に元のリポジトリの .venv を指定してください（この命令は venv を作らず PyPI へも取りに行きません）"
  cd "$REPO_ROOT"
  PYTHONPATH="$REPO_ROOT/tools/testharness${PYTHONPATH:+:$PYTHONPATH}" exec "$py" -m testharness --config "$REPO_ROOT/testharness.toml" "$@"
}

cmd_test_catalog() {
  check_root
  run_dev_tool app.maintenance.test_catalog "$@"
}

# 検索の評価の物差し（backend/tests/bench/search_bench.py）。本番の実データを読むだけで測る。
# 設定は CONTROL_DECK_CONFIG（本番を向けた設定）、python は BENCH_PYTHON（既定はこの clone の venv）。結果の置き場は BENCH_OUT。
cmd_bench() {
  check_root
  local what="${1:-}"; [[ -n "$what" ]] && shift
  case "$what" in
    search)
      local py="${BENCH_PYTHON:-$VENV/bin/python}"
      [[ -x "$py" ]] || die "python が見つかりません（BENCH_PYTHON か .venv）"
      PYTHONPATH="$REPO_ROOT/backend${PYTHONPATH:+:$PYTHONPATH}" exec "$py" "$REPO_ROOT/backend/tests/bench/search_bench.py" "$@" ;;
    *) die "使い方: ./deck.sh bench search [--entry …] [--type …] [--save 名前] [--compare 名前] [--gold FILE] [--list]" ;;
  esac
}

# ノードの代理（別のリポジトリ souten-yd/ControlDeckNode の手元の写し。CONTROLDECK_NODE_REPO で変える・既定 /data1tb/ControlDeck/ControlDeckNode）の配布。パッケージは写しの dist/ へ作り、node deploy もそこから送る。署名の鍵は NODE_AGENT_SIGNING_KEY（既定 ~/.keys/node-agent-release.pem）。無ければ署名なしで作り、警告する。
cmd_node_agent() {
  check_root
  local sub="${1:-}"; shift || true
  [ "$sub" = "package" ] || die "使い方: ./deck.sh node-agent package [--version X] [--dev] [--release [--notes F] [--dry-run]]"
  local py version="" release=0 dry=0 notes="" node_repo="${CONTROLDECK_NODE_REPO:-/data1tb/ControlDeck/ControlDeckNode}" dev=0
  [ -f "$node_repo/packaging/package.py" ] || die "ControlDeckNode の手元の写しがありません: $node_repo（git clone https://github.com/souten-yd/ControlDeckNode で取るか、環境変数 CONTROLDECK_NODE_REPO で場所を指す）"
  local out="$node_repo/dist/node-agent"
  py="$(existing_python)" || die "既存の Python 環境（.venv）が見つかりません"
  while [ $# -gt 0 ]; do
    case "$1" in
      --version) version="${2:-}"; shift 2 ;;
      --release) release=1; shift ;;
      --dry-run) dry=1; shift ;;
      --notes) notes="${2:-}"; [ -f "$notes" ] || die "ノートのファイルがありません: $notes"; shift 2 ;;
      --out-dir) out="${2:-}"; shift 2 ;;
      --dev) dev=1; out="$node_repo/dist/node-agent-dev"; shift ;;
      *) die "知らない引数です: $1" ;;
    esac
  done
  [ "$dev" = 0 ] || [ "$release" = 0 ] || die "--dev は Release に使えません"
  local args=(--out-dir "$out")
  [ "$dev" = 0 ] || args+=(--dev)
  [ -z "$version" ] || args+=(--version "$version")
  [ "$release" = 0 ] || args+=(--require-signature)
  "$py" -I "$node_repo/packaging/package.py" "${args[@]}" || die "パッケージを作れませんでした"
  [ "$release" = 1 ] || return 0
  [ -z "$(git -C "$node_repo" status --porcelain)" ] || die "コミットされていない変更があります。コミットしてから Release を作ってください"
  local ver tar rargs
  ver="$(sed -n 's/^__version__ = "\([^"]*\)".*/\1/p' "$node_repo/nodeagent.py" | head -n 1)"
  tar="$out/controldeck-node-agent-$ver.tar.gz"
  # ControlDeckNode の Release（タグは v<版>）。AONEXIS 本体の Release とは別のリポジトリ
  rargs=(release create "v$ver" "$tar" "$out/SHA256SUMS" "$tar.manifest.json" "$tar.manifest.sig" "$out/install.sh"
         -R souten-yd/ControlDeckNode --title "ノードの代理 $ver")
  if [ -n "$notes" ]; then rargs+=(--notes-file "$notes"); else rargs+=(--notes "ノードの代理（node-agent）$ver"); fi
  if [ "$dry" = 1 ]; then echo "（dry-run）gh ${rargs[*]}"; return 0; fi
  command -v gh >/dev/null || die "gh が要ります"
  exec gh "${rargs[@]}"
}

MODEL_SHARE_UNIT="control-deck-model-share.service"

cmd_model_share() {
  check_root
  local sub="${1:-}"; shift || true
  local py
  case "$sub" in
    install|start)
      local prod; prod="$(production_root)"
      if [ -n "$prod" ] && [ "$REPO_ROOT" != "$prod" ]; then
        die "共有の起動設定は本番の置き場（$prod）からだけ書きます（作業場所の unit は、消したとき止まるため）"
      fi
      local unit_dir="$HOME/.config/systemd/user" tmp
      mkdir -p "$unit_dir"
      tmp="$(mktemp "$unit_dir/.model-share.XXXXXX")"
      sed -e "s|@REPO_ROOT@|$REPO_ROOT|g" "$REPO_ROOT/deploy/systemd/control-deck-model-share.service.in" > "$tmp"
      chmod 0644 "$tmp"; mv "$tmp" "$unit_dir/$MODEL_SHARE_UNIT"
      systemctl --user daemon-reload
      if [ "$sub" = start ]; then systemctl --user restart "$MODEL_SHARE_UNIT" && sleep 1 && systemctl --user --no-pager --lines=5 status "$MODEL_SHARE_UNIT" || true; fi ;;
    stop) systemctl --user stop "$MODEL_SHARE_UNIT" ;;
    status) systemctl --user --no-pager --lines=8 status "$MODEL_SHARE_UNIT" || true ;;
    serve|list)
      py="$(existing_python)" || die "既存の Python 環境（.venv）が見つかりません"
      cd "$REPO_ROOT/backend"; exec "$py" -m app.model_share "$sub" ;;
    hash)
      [ $# -ge 1 ] || die "使い方: ./deck.sh model-share hash <パス…> | hash --import <sha256sum 形式のファイル>"
      py="$(existing_python)" || die "既存の Python 環境（.venv）が見つかりません"
      cd "$REPO_ROOT/backend"
      if [ "$1" = "--import" ]; then exec "$py" -m app.model_share hash "$@"; fi
      # 重い読み出し。CPU もディスクも低い優先度で（LLM・Web を邪魔しない）
      exec nice -n 19 ionice -c3 "$py" -m app.model_share hash "$@" ;;
    *) die "使い方: ./deck.sh model-share install|start|stop|status|serve|list|hash <パス…>" ;;
  esac
}

cmd_route_map() {
  check_root
  run_dev_tool app.route_map "$@"
}

cmd_simbench() {
  check_root
  run_dev_tool app.simbench.cli "$@"
}

cmd_ocw() {
  check_root
  run_dev_tool app.simbench.ocw_cli "$@"
}

cmd_devctx() {
  check_root
  run_dev_tool app.knowledge.dev_context_eval "$@"
}

cmd_simrefs() {
  check_root
  run_dev_tool app.simbench.refs_cli "$@"
}

cmd_feature_map() {
  check_root
  run_dev_tool app.feature_map "$@"
}

# 生成物の docs のぶつかりを自動で解く merge driver を、この clone の git config に登録する。
cmd_git_setup() {
  check_root
  run_dev_tool app.maintenance.git_merge "$@"
}

# 変更を「共通・Linux・Mac」に分けて出す。--notes は Release ノートに両方の OS の節と検証があるかを検査する。
cmd_os_scope() {
  check_root
  run_dev_tool app.maintenance.os_scope "$@"
}

# Release の前の関門。本物の GitHub へ読むだけの通信をして、更新の確認が成り立つかを確かめる（何もダウンロード・適用しない）。
cmd_release_check() {
  check_root
  run_dev_tool app.maintenance.release_check "$@"
}

cmd_access_gate_migrate() {
  check_root
  run_dev_tool app.knowledge.patent_idea_migrate "$@"
}

# Mac で伝達ルートを実際に動かして確かめる（使い捨てのサーバー・偽の LLM と CLI。終わったら全部片付ける）
cmd_route_check() {
  check_root
  local py
  py="$(existing_python)" || die "既存の Python 環境（.venv）が見つかりません"
  exec "$py" "$REPO_ROOT/deploy/macos/check-routes.py" "$@"
}

cmd_route_verify() {
  check_root
  run_dev_tool app.route_verify "$@"
}

# 開発の関門。作業の完了の前に流す（差分に応じた検査。合否は終了コード）。
cmd_dev_check() {
  check_root
  run_dev_tool app.maintenance.dev_check "$@"
}

# つまずきの台帳（掲示板 段 2）。ingest＝関門・試験の台帳・訂正の出来事を指紋つきで Noesis へ送る（--dry-run で件数だけ・--github でマージ後の直しも）／hint＝誤りの文から既知の直し方を引く／rate＝再発率。
# ペア済みの推論ノード（node-agent）の遠隔の操作（app/models_mgmt/node_cli.py。Web の API と同じ部品・監査つき）
cmd_node() {
  check_root
  run_dev_tool app.models_mgmt.node_cli "$@"
}

# 試験やコマンドを、この機械とほかの機械へ配って動かす（app/work/cli.py。約束は docs/distributed-work.md）
cmd_work() {
  check_root
  export AONEXIS_WORK_DIR="$PWD"
  run_dev_tool app.work.cli "$@"
}

# Add-on の道具を端末・Claude Code・Codex から使う（app/addons/tool_cli.py）。ほかの機械で動く Add-on も同じ名前で使える
cmd_addon() {
  check_root
  export AONEXIS_WORK_DIR="$PWD"
  if [ "$(uname -s)" = Darwin ]; then        # Mac の Python と設定は、ソースの外の導入先にある
    ensure_installed
    cd "$REPO_ROOT/backend"
    exec "$VENV/bin/python" -m app.addons.tool_cli "$@"
  fi
  run_dev_tool app.addons.tool_cli "$@"
}

cmd_pitfalls() {
  check_root
  run_dev_tool app.board.pitfalls "$@"
}

# 開発の物差し（週ごとの基準値）。関門の記録・GitHub の PR・試験の台帳を読み、結果を data_dir/dev-metrics/ へ保存する（--no-save で保存しない。docs/PLAN-board-and-skills.md 段 0）。
cmd_dev_metrics() {
  check_root
  run_dev_tool app.maintenance.dev_metrics "$@"
}

# 画面の見た目の関門。撮影の PNG を、画像を読めるローカルのモデルに見せて問題を JSON で返させる。
cmd_ui_review() {
  check_root
  run_dev_tool app.maintenance.visual_review "$@"
}

cmd_knowledge() {
  local sub="${1:-}"
  case "$sub" in
    search) shift ;;
    *) echo "使い方: ./deck.sh knowledge search \"<問い>\" [--field 欄] [--collection 名] [--limit N] [--consumer cloud|local|human] [--json]" >&2; exit 2 ;;
  esac
  ensure_installed
  cd "$REPO_ROOT/backend"
  exec "$VENV/bin/python" -m app.knowledge.search_cli "$@"
}

cmd_atlas() {
  case "${1:-}" in
    backfill|status) ;;
    *) echo "使い方: ./deck.sh atlas backfill [--collection 名[,名]] [--kind book] [--dry-run]  |  ./deck.sh atlas status [--json]" >&2; exit 2 ;;
  esac
  ensure_installed
  cd "$REPO_ROOT/backend"
  exec "$VENV/bin/python" -m app.knowledge.atlas_cli "$@"
}

cmd_knowledge_migrate() {
  ensure_installed
  cd "$REPO_ROOT/backend"
  exec "$VENV/bin/python" -m app.knowledge.migrate "$@"
}

cmd_knowledge_rebuild() {
  ensure_installed
  cd "$REPO_ROOT/backend"
  exec "$VENV/bin/python" -m app.knowledge.rebuild "$@"
}

cmd_knowledge_storage() {
  ensure_installed
  cd "$REPO_ROOT/backend"
  exec "$VENV/bin/python" -m app.knowledge.storage_cli "$@"
}

cmd_opencode_cleanup() {
  # 使い終わった Nexarch の OpenCode 設定フォルダ（期限の短い MCP の鍵入り）を消す。動いている実行の物は残す。--dry-run / --all-stale
  ensure_installed
  cd "$REPO_ROOT/backend"
  exec "$VENV/bin/python" -m app.integrations.opencode.provider "$@"
}

cmd_knowledge_chat_autosave() {
  ensure_installed
  cd "$REPO_ROOT/backend"
  exec "$VENV/bin/python" -m app.knowledge.chat_autosave_cleanup "$@"
}

cmd_knowledge_import() {
  ensure_installed
  cd "$REPO_ROOT/backend"
  exec "$VENV/bin/python" -m app.knowledge.bulk_cli import "$@"
}

cmd_knowledge_export() {
  ensure_installed
  cd "$REPO_ROOT/backend"
  exec "$VENV/bin/python" -m app.knowledge.bulk_cli export "$@"
}

cmd_wiki_concepts() {
  ensure_installed
  cd "$REPO_ROOT/backend"
  exec nice -n 19 "$VENV/bin/python" -m app.knowledge.wiki_dump "$@"
}

cmd_change_class() {
  ensure_installed
  cd "$REPO_ROOT/backend"
  exec "$VENV/bin/python" -m app.maintenance.change_policy "$@"
}

cmd_backup() {
  check_root
  [ "$(uname -s)" != Darwin ] || exec bash "$REPO_ROOT/scripts/backup.sh" "$@"      # Mac は導入先の venv を使う（OS の python3 は古い）
  check_python; ensure_venv; load_database_env
  exec bash "$REPO_ROOT/scripts/backup.sh" "$@"
}

# GNOME Remote Desktop を設定してこの PC を Web から操作可能にする。
# 既定はヘッドレス（--system: 接続時に仮想セッションを作成、物理画面は不要）。
# --active で現在のログインセッションを共有する。
cmd_enable_desktop() {
  check_root; check_python; ensure_venv

  local mode="headless"
  [ "${1:-}" = "--active" ] && mode="active"

  command -v openssl >/dev/null || die "openssl が必要です: sudo apt install openssl"

  # guacd（トンネルに必須）
  if ! command -v guacd >/dev/null; then
    info "guacd（ブラウザ接続に必須）を導入します（sudo が必要です）..."
    sudo apt-get install -y -qq guacd || die "guacd の導入に失敗しました。手動で: sudo apt install guacd"
  fi

  if [ "$mode" = "headless" ]; then
    # ヘッドレスは xrdp を使う（OS 同梱 guacd 1.3.0/FreeRDP2 と互換。
    # GNOME Remote Desktop は FreeRDP3 系で OS 同梱 guacd と非互換のため使わない）。
    if ! command -v xrdp >/dev/null; then
      info "xrdp を導入します（sudo が必要です）..."
      sudo apt-get install -y -qq xrdp || die "xrdp の導入に失敗しました: sudo apt install xrdp"
    fi
    # xrdp セッション用の軽量デスクトップ（XFCE）。GNOME の同時 1 セッション制約を避ける。
    if ! command -v xfce4-session >/dev/null; then
      info "xrdp セッション用に XFCE を導入します（sudo が必要です）..."
      sudo apt-get install -y -qq xfce4 xfce4-goodies dbus-x11 || warn "XFCE の導入に失敗しました"
    fi
    # このユーザーの xrdp セッションで XFCE を起動する設定
    if command -v xfce4-session >/dev/null; then
      # コンソール GNOME セッションと D-Bus/ディスプレイが競合しないよう、
      # 分離した専用セッションバス(dbus-run-session)で XFCE を起動する。
      {
        echo '#!/bin/sh'
        echo '# AONEXIS: xrdp セッション用（分離 D-Bus で XFCE 起動）'
        echo 'unset WAYLAND_DISPLAY'
        echo 'unset DBUS_SESSION_BUS_ADDRESS'
        echo '# GTK3 は WAYLAND_DISPLAY なしでも wayland-0 ソケットへ接続しようとするため、'
        echo '# コンソール GNOME(Wayland) と併存するホストでは X11 バックエンドを強制する。'
        echo '# これがないと xfce4-panel/xfdesktop がモニター0個の Wayland を掴んで segfault し黒画面になる。'
        echo 'export GDK_BACKEND=x11'
        echo 'export QT_QPA_PLATFORM=xcb'
        echo 'export CLUTTER_BACKEND=x11'
        echo 'export XDG_SESSION_TYPE=x11'
        echo 'export XDG_CURRENT_DESKTOP=XFCE'
        echo 'export XDG_SESSION_DESKTOP=xfce'
        echo 'exec dbus-run-session -- xfce4-session'
      } > "$HOME/.xsession"
      chmod +x "$HOME/.xsession"
      info "XFCE を xrdp セッションに設定しました（~/.xsession、分離 D-Bus）。"
    fi
    # GNOME Remote Desktop が 3389 を占有していれば解放
    if command -v grdctl >/dev/null; then
      sudo grdctl --system rdp disable 2>/dev/null || true
      sudo systemctl restart gnome-remote-desktop.service 2>/dev/null || true
    fi
    sudo systemctl enable --now xrdp || die "xrdp サービスを開始できませんでした"
    info "xrdp を有効化しました（接続時に XFCE の新規セッションを作成、ログインはシステムアカウント）。"
  else
    command -v grdctl >/dev/null || die "gnome-remote-desktop が必要です: sudo apt install gnome-remote-desktop"
    warn "アクティブセッション共有は GNOME Remote Desktop を使います。OS 同梱の guacd 1.3.0 とは"
    warn "  RDP 非互換の場合があります（動かない場合はヘッドレス=xrdp を使ってください）。"
    local data_dir; data_dir="$(cd "$REPO_ROOT/backend" && CONTROL_DECK_CONFIG="$REPO_ROOT/config/config.yaml" "$VENV/bin/python" -c 'from app.config import data_dir; print(data_dir())')"
    local crt="$data_dir/grd-tls.crt" key="$data_dir/grd-tls.key"
    [ -f "$crt" ] || { openssl req -new -newkey rsa:2048 -days 3650 -nodes -x509 -subj "/CN=control-deck-rdp" -out "$crt" -keyout "$key" 2>/dev/null; chmod 600 "$key"; }
  fi

  # 認証情報: 環境変数があれば非対話、なければ TTY で入力
  # ヘッドレス(xrdp)はシステムアカウントで PAM 認証、active はGNOME RD の RDP 認証
  local rdp_user rdp_pass rdp_pass2 prompt_user
  [ "$mode" = "headless" ] && prompt_user="ログインユーザー名（システムアカウント）" || prompt_user="RDP ユーザー名"
  if [ -n "${RDP_USERNAME:-}" ] && [ -n "${RDP_PASSWORD:-}" ]; then
    rdp_user="$RDP_USERNAME"; rdp_pass="$RDP_PASSWORD"
  elif [ -t 0 ]; then
    read -rp "${prompt_user} [${USER}]: " rdp_user
    rdp_user="${rdp_user:-$USER}"
    read -rsp "パスワード: " rdp_pass; echo
    read -rsp "パスワード（確認）: " rdp_pass2; echo
    [ "$rdp_pass" = "$rdp_pass2" ] || die "パスワードが一致しません"
  else
    die "対話端末がありません。実端末で実行するか、環境変数 RDP_USERNAME / RDP_PASSWORD を指定してください"
  fi
  [ -n "$rdp_pass" ] || die "パスワードは必須です"

  if [ "$mode" = "active" ]; then
    info "GNOME Remote Desktop を設定しています（active）..."
    grdctl rdp set-tls-cert "$crt"
    grdctl rdp set-tls-key "$key"
    grdctl rdp set-credentials "$rdp_user" "$rdp_pass"
    grdctl rdp enable
  fi

  # config を有効化
  if ! grep -qs 'remote_desktop' "$REPO_ROOT/config/config.yaml" 2>/dev/null; then
    printf '\nremote_desktop:\n  enabled: true\n  guacd_host: 127.0.0.1\n  guacd_port: 4822\n' >> "$REPO_ROOT/config/config.yaml"
  fi

  # AONEXIS に接続を登録（headless=xrdp は security=any、active=GNOME RD は tls）
  local sec="any"; [ "$mode" = "active" ] && sec="tls"
  ( cd "$REPO_ROOT/backend" && \
    CONTROL_DECK_CONFIG="$REPO_ROOT/config/config.yaml" \
    RDP_NAME="ServerPC" RDP_HOST="127.0.0.1" RDP_PORT="3389" \
    RDP_USERNAME="$rdp_user" RDP_PASSWORD="$rdp_pass" RDP_SECURITY="$sec" \
    "$VENV/bin/python" -m app.cli register-local-desktop )

  echo ""
  info "完了しました。Web の「リモート」から「ServerPC」に接続できます。"
  warn "セキュリティ: RDP は 3389 番で待ち受けます。外部からのアクセスはファイアウォールや"
  warn "  Tailscale/VPN で遮断し、必ず AONEXIS 経由で利用してください。"
  [ "$mode" = "headless" ] && info "ヘッドレス: 接続時に仮想セッションが作成されます（物理画面は不要）。"
}

cmd_disable_desktop() {
  if [ "${1:-}" = "--active" ]; then
    command -v grdctl >/dev/null && grdctl rdp disable && info "アクティブセッション共有を無効化しました"
  else
    # ヘッドレス=xrdp を停止
    sudo systemctl disable --now xrdp 2>/dev/null && info "ヘッドレス（xrdp）を無効化しました" \
      || warn "xrdp を停止できませんでした"
  fi
}

cmd_restore() {
  check_root
  [ "$(uname -s)" != Darwin ] || exec bash "$REPO_ROOT/scripts/restore.sh" "$@"      # Mac は導入先の venv を使う（OS の python3 は古い）
  check_python; ensure_venv; load_database_env
  exec bash "$REPO_ROOT/scripts/restore.sh" "$@"
}

cmd_searxng() {
  check_root
  exec bash "$REPO_ROOT/scripts/setup-searxng.sh" "$@"
}

cmd_rustxng() {
  check_root
  exec bash "$REPO_ROOT/scripts/setup-rustxng.sh" "$@"
}

# 番人（ゲーム中は AONEXIS を落とす。docs/design-one-code.md）。off = 手で「使わない」・on = 元に戻す・status = 今の様子
cmd_guard() {
  check_root
  exec "$(existing_python)" -I "$REPO_ROOT/guard/aonexis_guard.py" "${1:-status}"
}

# Only called from an explicitly requested ControlDeck updater worker.
# Installing dependencies and rebuilding here is intentional; never from server startup.
cmd_update_prepare() {
  check_root
  check_python
  ensure_venv
  ensure_config
  if lends; then return; fi
  ensure_node
  (cd "$REPO_ROOT/frontend" && npm ci --silent --no-fund --no-audit)
  sha256sum "$REPO_ROOT/frontend/package-lock.json" | cut -d' ' -f1 > "$REPO_ROOT/frontend/node_modules/.deck-lock-stamp"
  (cd "$REPO_ROOT/frontend" && npm run build --silent)
}

cmd_feature() {
  [ $# -ge 1 ] || die "使用方法: ./deck.sh feature <status|install|update|enable|disable|uninstall> [feature-id]"
  local action="$1"
  local feature="${2:-opencode-v2}"
  case "$action" in status|install|update|enable|disable|uninstall) ;; *)
    die "feature操作は status/install/update/enable/disable/uninstall のいずれかです" ;;
  esac
  check_root; check_python; ensure_venv; ensure_config
  (cd "$REPO_ROOT/backend" && "$VENV/bin/python" -m app.features.cli "$action" "$feature")
  if [ "$action" != "status" ] && [ "$action" != "update" ] && service_installed && systemctl --user is-active --quiet "$SERVICE"; then
    info "feature登録状態を反映するためWebサービスを再起動します"
    systemctl --user restart "$SERVICE"
  fi
}

cmd_plugin() {
  [ $# -ge 1 ] || die "使用方法: ./deck.sh plugin <list|validate|install|enable|disable|uninstall> [manifest|ID]"
  local action="$1"
  shift
  case "$action" in list|validate|install|enable|disable|uninstall) ;; *)
    die "plugin操作は list/validate/install/enable/disable/uninstall のいずれかです" ;;
  esac
  if [ "$action" = "validate" ] || [ "$action" = "install" ]; then
    [ $# -eq 1 ] || die "$action にはmanifest pathを1つ指定してください"
    local manifest_path
    manifest_path="$(realpath -e -- "$1")" || die "manifestが見つかりません: $1"
    set -- "$manifest_path"
  fi
  check_root; check_python; ensure_venv; ensure_config
  (cd "$REPO_ROOT/backend" && "$VENV/bin/python" -m app.plugins.cli "$action" "$@")
}

cmd_ext() {
  [ $# -eq 2 ] || die "使用方法: ./deck.sh ext lint <manifest>"
  local action="$1"
  [ "$action" = "lint" ] || die "ext操作は lint のみ対応しています"
  local manifest_path
  manifest_path="$(realpath -e -- "$2")" || die "manifestが見つかりません: $2"
  ensure_installed
  (cd "$REPO_ROOT/backend" && "$VENV/bin/python" -m app.addons.cli lint "$manifest_path")
}

# 依存導入（pip / npm / Playwright）を走らせる前に、キャッシュ先を data_dir 配下へ固定する。
export_cache_paths

case "${1:-start}" in
  start)   cmd_start ;;
  service) cmd_service ;;
  stop)    cmd_stop ;;
  status)  cmd_status ;;
  admin)   shift; cmd_admin "$@" ;;
  passwd)  shift; cmd_passwd "$@" ;;
  reset-totp) shift; cmd_reset_totp "$@" ;;
  database) shift; cmd_database "$@" ;;
  backup)  shift; cmd_backup "$@" ;;
  restore) shift; cmd_restore "$@" ;;
  enable-desktop)  shift; cmd_enable_desktop "$@" ;;
  disable-desktop) shift; cmd_disable_desktop "$@" ;;
  test)    shift; cmd_test "$@" ;;
  e2e)     shift; cmd_e2e "$@" ;;
  sandbox) shift; cmd_sandbox "$@" ;;
  tests)   shift; cmd_tests "$@" ;;
  test-catalog) shift; cmd_test_catalog "$@" ;;
  bench) shift; cmd_bench "$@" ;;
  node-agent) shift; cmd_node_agent "$@" ;;
  node) shift; cmd_node "$@" ;;
  work) shift; cmd_work "$@" ;;
  addon) shift; cmd_addon "$@" ;;
  model-share) shift; cmd_model_share "$@" ;;
  route-map) shift; cmd_route_map "$@" ;;
  opencode-cleanup) shift; cmd_opencode_cleanup "$@" ;;
  simbench) shift; cmd_simbench "$@" ;;
  devctx) shift; cmd_devctx "$@" ;;
  simrefs) shift; cmd_simrefs "$@" ;;
  ocw) shift; cmd_ocw "$@" ;;
  feature-map) shift; cmd_feature_map "$@" ;;
  route-check) shift; cmd_route_check "$@" ;;
  route-verify) shift; cmd_route_verify "$@" ;;
  access-gate-migrate) shift; cmd_access_gate_migrate "$@" ;;
  git-setup) shift; cmd_git_setup "$@" ;;
  release-check) shift; cmd_release_check "$@" ;;
  os-scope) shift; cmd_os_scope "$@" ;;
  dev-check) shift; cmd_dev_check "$@" ;;
  pitfalls) shift; cmd_pitfalls "$@" ;;
  dev-metrics) shift; cmd_dev_metrics "$@" ;;
  ui-review) shift; cmd_ui_review "$@" ;;
  knowledge) shift; cmd_knowledge "$@" ;;
  atlas) shift; cmd_atlas "$@" ;;
  knowledge-migrate) shift; cmd_knowledge_migrate "$@" ;;
  knowledge-storage) shift; cmd_knowledge_storage "$@" ;;
  knowledge-chat-autosave) shift; cmd_knowledge_chat_autosave "$@" ;;
  knowledge-import) shift; cmd_knowledge_import "$@" ;;
  knowledge-export) shift; cmd_knowledge_export "$@" ;;
  wiki-concepts) shift; cmd_wiki_concepts "$@" ;;
  knowledge-rebuild) shift; cmd_knowledge_rebuild "$@" ;;
  change-class) shift; cmd_change_class "$@" ;;
  approval) shift; cmd_approval "$@" ;;
  searxng) shift; cmd_searxng "$@" ;;
  rustxng) shift; cmd_rustxng "$@" ;;
  feature) shift; cmd_feature "$@" ;;
  update-prepare) shift; cmd_update_prepare "$@" ;;
  guard) shift; cmd_guard "$@" ;;
  plugin)  shift; cmd_plugin "$@" ;;
  ext)     shift; cmd_ext "$@" ;;
  -h|--help|help)
    sed -n '3,16p' "$0" ;;
  *)
    die "不明なコマンド: $1（./deck.sh help を参照）" ;;
esac
