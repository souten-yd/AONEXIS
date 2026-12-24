#!/bin/bash
# AONEXIS を Mac（Apple シリコン）へ導入・更新する。管理者権限・Homebrew・シェルの設定の変更は要らない。
#   deploy/macos/install.sh [--root <導入先>] [--port <番号>] [--name <名前>] [--no-service]
#   deploy/macos/install.sh --uninstall [--name <名前>]     自動起動だけを外す（データ・設定は残す）
#   deploy/macos/install.sh --prepare-only [--root <導入先>] [--name <名前>]   部品と画面だけを整える（画面からの更新が使う。自動起動に触れない）
# 既定: 導入先 ~/ControlDeck・ポート 8765・名前 web。待ち受けはこの Mac の中だけ（127.0.0.1）。
# 更新は画面（設定 › 更新とバックアップ）からできる。手で行うなら、新しい版のソースで同じ命令をもう一度流す。設定とデータはそのまま使い、変わった部品だけを入れ直す。
#
# 置く場所: 導入先の下（python・venv・tools・cache・config・data・models・logs）と、このソースの frontend/dist・node_modules。
# 外に置くのは自動起動の設定 ~/Library/LaunchAgents/com.controldeck.<名前>.plist と <名前>-logs・<名前>-awake。
# Xcode か Command Line Tools があれば、専用の窓とメニューバーのアプリ <導入先>/AONEXIS.app も作る（無ければブラウザで使う）。
# アプリを開くと、macOS が ~/Library/{WebKit,Caches,HTTPStorages}/com.controldeck.mac にログインと一時データを置く。
# 取得する物: uv（GitHub）・Python（uv 経由）・Python の部品（PyPI）・画面のビルドが要るときだけ Node.js（nodejs.org）と npm の部品。
set -euo pipefail
umask 077

UV_VERSION=0.14.0
UV_SHA256=9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1
NODE_VERSION=v26.15.1
NODE_SHA256=61736b6519adcc3142aba5a7cffe0763cd750f96b58a27ea4c95f109d9fe6515
PYTHON_VERSION=3.12

die() { echo "エラー: $*" >&2; exit 1; }
info() { echo "▸ $*"; }
usage() { sed -n '3,6s/^# *//p' "$0" >&2; exit 2; }

root="$HOME/ControlDeck" port="" name=web service=1 uninstall=0 prepare=0
while [ $# -gt 0 ]; do
  case "$1" in
    --root) [ $# -ge 2 ] || usage; root="$2"; shift 2 ;;
    --port) [ $# -ge 2 ] || usage; port="$2"; shift 2 ;;
    --name) [ $# -ge 2 ] || usage; name="$2"; shift 2 ;;
    --no-service) service=0; shift ;;
    --uninstall) uninstall=1; shift ;;
    --prepare-only) prepare=1; shift ;;
    *) usage ;;
  esac
done

[ "$(uname -s)" = Darwin ] || die "macOS 用です（Linux は ./deck.sh）"
[ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" = 1 ] || die "Apple シリコンの Mac が必要です"
[ "$(id -u)" != 0 ] || die "root では動かしません（sudo を付けずに実行してください）"
[[ "$name" =~ ^[a-z][a-z0-9-]{0,20}$ ]] || die "--name は小文字の英数字と - だけです"
[[ -z "$port" || ( "$port" =~ ^[1-9][0-9]{3,4}$ && "$port" -ge 1024 && "$port" -le 65535 ) ]] || die "--port は 1024〜65535 です"
case "$root" in /*) ;; *) die "--root は絶対パスで書きます" ;; esac
[[ "$root" != *[\"\\$'\n']* ]] || die "--root に使えない文字があります"

repo="$(cd "$(dirname "$0")/../.." && pwd)"
here="$repo/deploy/macos"

if [ "$uninstall" = 1 ]; then
  for item in "$name" "$name-logs" "$name-awake" "$name-update"; do "$here/service.sh" uninstall "$item"; done
  echo "自動起動を外しました。データと設定は残っています（既定の場所は ~/ControlDeck）。"
  exit 0
fi

config="$root/config/config.yaml"
[ "$prepare" = 0 ] || [ -f "$config" ] || die "まだ導入されていません: $root"
mkdir -p "$root"/{tools,cache,config,data,models,logs}
chmod 700 "$root/config" "$root/data"
work="$(mktemp -d "$root/cache/install.XXXXXX")"
trap 'rm -rf "$work"' EXIT

fetch() {  # URL SHA-256 出力先
  curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --retry 2 --max-time 600 -o "$3" "$1" \
    || die "取得できません: $1"
  echo "$2  $3" | shasum -a 256 -c - >/dev/null 2>&1 || die "検証値が合いません（使わずに止めます）: $1"
}

uv="$root/tools/uv-$UV_VERSION/uv"
if [ ! -x "$uv" ]; then
  info "uv $UV_VERSION を取得しています（約 15MB）"
  fetch "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-aarch64-apple-darwin.tar.gz" "$UV_SHA256" "$work/uv.tar.gz"
  tar -xzf "$work/uv.tar.gz" -C "$work"
  mkdir -p "$(dirname "$uv")"
  mv "$work/uv-aarch64-apple-darwin/uv" "$uv"
fi
export UV_CACHE_DIR="$root/cache/uv" UV_PYTHON_INSTALL_DIR="$root/python" UV_PYTHON_PREFERENCE=only-managed
export UV_PYTHON_INSTALL_BIN=0 UV_NO_CONFIG=1 UV_NO_PROGRESS=1 PYTHONPYCACHEPREFIX="$root/cache/pycache"

python="$root/venv/bin/python"
if [ ! -x "$python" ]; then
  info "Python $PYTHON_VERSION の環境を作っています"
  "$uv" venv --quiet --python "$PYTHON_VERSION" "$root/venv"
fi
requirements="$(shasum -a 256 "$repo/backend/requirements.txt" | cut -d' ' -f1)"
if [ "$(cat "$root/venv/.req-stamp" 2>/dev/null || true)" != "$requirements" ]; then
  info "Python の部品を入れています"
  rm -f "$root/venv/.req-stamp"      # 途中で止まったら、前の版へ戻すときにも入れ直す
  # 通信できないときは、前に取得した物だけで試す（前の版へ戻すときは、これで足りる）
  "$uv" pip install --quiet --python "$python" -r "$repo/backend/requirements.txt" \
    || "$uv" pip install --offline --quiet --python "$python" -r "$repo/backend/requirements.txt"
  echo "$requirements" > "$root/venv/.req-stamp"
fi

# 画面を作り直すかは、元のソースの中身で決める。印は dist の中に置き、作り直しで一緒に消える。
# 作り直す前の画面を 1 つだけ控えておき、前の版へ戻すときはそれを使う（作り直しも通信も要らない。2 つ以上前の版へ戻すときは作り直す）
frontend_mark() {
  (cd "$repo/frontend" && find . \( -name node_modules -o -name dist -o -name e2e -o -name test-results -o -name playwright-report \) -prune \
    -o -type f ! -name '*.tsbuildinfo' ! -name .DS_Store -print0 | LC_ALL=C sort -z | xargs -0 shasum -a 256; echo "$NODE_VERSION") | shasum -a 256 | cut -d' ' -f1
}
built() { cat "$1/.source-mark" 2>/dev/null || true; }
dist="$repo/frontend/dist/index.html"
previous="$root/cache/dist-previous"
mark="$(frontend_mark)"
if [ "$(built "$repo/frontend/dist")" != "$mark" ] && [ "$(built "$previous")" = "$mark" ]; then
  info "控えておいた画面へ戻しています"
  rm -rf "$repo/frontend/dist"
  mv "$previous" "$repo/frontend/dist"
fi
if [ ! -f "$dist" ] || [ "$(built "$repo/frontend/dist")" != "$mark" ]; then
  if [ -n "$(built "$repo/frontend/dist")" ]; then      # 途中で壊れた画面（印が無い）は控えない
    cp -cR "$repo/frontend/dist" "$work/dist"
    rm -rf "$previous"
    mv "$work/dist" "$previous"
  fi
  node="$root/tools/node-$NODE_VERSION"
  if [ ! -x "$node/bin/node" ]; then
    info "Node.js $NODE_VERSION を取得しています（約 58MB。画面のビルドにだけ使います）"
    fetch "https://nodejs.org/dist/$NODE_VERSION/node-$NODE_VERSION-darwin-arm64.tar.gz" "$NODE_SHA256" "$work/node.tar.gz"
    tar -xzf "$work/node.tar.gz" -C "$work"
    mv "$work/node-$NODE_VERSION-darwin-arm64" "$node"
  fi
  info "画面をビルドしています（数分かかることがあります）"
  # HOME を作業場所へ向け、~/.npmrc・~/.npm を読み書きさせない。中継（HTTPS_PROXY）を通す決まりの Mac では、npm にも同じ中継を渡す
  (cd "$repo/frontend" && env -i HOME="$work" TMPDIR="$work" LANG=ja_JP.UTF-8 PATH="$node/bin:/usr/bin:/bin" npm_config_cache="$root/cache/npm" \
    ${HTTPS_PROXY:+HTTPS_PROXY="$HTTPS_PROXY"} npm_config_update_notifier=false /bin/sh -c 'npm ci --silent --no-fund --no-audit && npm run build --silent') || die "画面のビルドに失敗しました"
  [ -f "$dist" ] || die "画面のビルドの結果がありません"
  echo "$mark" > "$repo/frontend/dist/.source-mark"
fi

if [ ! -f "$config" ]; then
  info "設定を作っています: $config"
  cat > "$config" <<YAML
# AONEXIS（Mac）の設定。書ける項目の一覧はソースの config/config.example.yaml
server:
  host: 127.0.0.1   # この Mac の中だけ。LAN へ開くなら 0.0.0.0（先に Tailscale か HTTPS を検討する）
  port: ${port:-8765}
data_dir: "$root/data"
# Files と Models で開いてよい場所。既定は無し。使うなら次の 2 行の # を外し、AONEXIS を起動し直す（鍵・パスワードの場所は常に開けない）
# files:
#   allowed_roots: ["$HOME"]
ui:
  app_name: "AONEXIS"
YAML
elif [ -n "$port" ]; then
  echo "注意: 設定が既にあるので --port は使いません（$config を直してください）" >&2
fi

export CONTROL_DECK_CONFIG="$config"
cd "$repo/backend"
port="$("$python" -c 'from app.config import get_config; print(get_config().server.port)')" || die "設定を読めません: $config"

app_mark() { (cat "$here"/app/*.swift "$here/build-app.sh" "$repo/frontend/public/icon-512.png"; echo "$port $name") | shasum -a 256 | cut -d' ' -f1; }
build_app() {  # 作れなくても、導入・更新は続ける（ブラウザで使える）
  info "アプリを作っています: $root/AONEXIS.app"
  app_mark > "$root/cache/app-mark"      # 作れなくても残す（同じ物を更新のたびに試さない。install.sh を流し直せば試す）
  "$here/build-app.sh" "$root" --port "$port" --name "$name" >/dev/null || echo "注意: アプリを作れませんでした。ブラウザで使えます。" >&2
}

if [ "$prepare" = 1 ]; then
  if [ -d "$root/AONEXIS.app" ] && [ "$(cat "$root/cache/app-mark" 2>/dev/null || true)" != "$(app_mark)" ]; then build_app; fi
  echo "部品と画面を整えました"
  exit 0
fi
if [ "$service" = 0 ]; then
  echo "導入しました（自動起動は登録していません）。起動: \"$here/run-web.sh\" \"$root\""
  exit 0
fi
# 登録し直すときは自分の分を先に止める。それでもポートが使われていれば、別のものなので触らずに止まる。
"$here/service.sh" uninstall "$name" >/dev/null
if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
  die "ポート $port は別のアプリが使っています。$config の port を変えて、もう一度実行してください"
fi
if xcode-select -p >/dev/null 2>&1; then build_app; fi
info "自動起動に登録しています"
"$here/service.sh" install "$name" --log-dir "$root/logs" -- "$here/run-web.sh" "$root" >/dev/null
"$here/service.sh" install "$name-logs" --log-dir "$root/logs" --every 3600 -- "$here/rotate-logs.sh" "$root/logs" >/dev/null
"$here/service.sh" install "$name-awake" --log-dir "$root/logs" -- /usr/bin/caffeinate -i -s >/dev/null
for _ in $(seq 120); do
  if curl --fail --silent --max-time 2 "http://127.0.0.1:$port/api/v1/health" >/dev/null; then
    users="$("$python" -c 'from sqlalchemy import text
from app.database import engine
with engine.connect() as c: print(c.execute(text("SELECT COUNT(*) FROM users")).scalar_one())' 2>/dev/null || echo "?")"
    echo "動いています: http://127.0.0.1:$port/"
    [ "$users" != 0 ] || cat <<MESSAGE
最初の管理者を作ってください（パスワードは画面に出ません）:
  cd "$repo/backend" && CONTROL_DECK_CONFIG="$config" "$python" -m app.cli create-admin <名前>
MESSAGE
    exit 0
  fi
  sleep 1
done
die "起動を確かめられません。ログ: $root/logs/$name.log"
