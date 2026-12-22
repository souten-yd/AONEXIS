#!/usr/bin/env bash
# リストア: backup.sh が作成した tar.gz から DB / 設定 / ユニットを復元する。
# 使用: ./deck.sh restore <アーカイブ.tar.gz>
# 注意: 既存の DB / 設定を上書きするため、事前に自動で退避コピーを取る。
set -euo pipefail
# Mac の導入先（deploy/macos/install.sh の既定）。別の場所なら CONTROL_DECK_ROOT で指定する
if [ "$(uname -s)" = Darwin ]; then
  export CONTROL_DECK_ROOT="${CONTROL_DECK_ROOT:-$HOME/ControlDeck}"
  export CONTROL_DECK_CONFIG="$CONTROL_DECK_ROOT/config/config.yaml"
fi
source "$(dirname "${BASH_SOURCE[0]}")/lib_paths.sh"

ARCHIVE="${1:-}"
[ -n "$ARCHIVE" ] && [ -f "$ARCHIVE" ] || { echo "使用方法: ./deck.sh restore <アーカイブ.tar.gz>" >&2; exit 1; }

DATA_DIR="$(resolve_data_dir)"
VENV="$REPO_ROOT/.venv"
UNIT_DIR="$HOME/.config/systemd/user"
CONFIG_DIR="$REPO_ROOT/config"
if [ -n "${CONTROL_DECK_ROOT:-}" ]; then
  VENV="$CONTROL_DECK_ROOT/venv"
  UNIT_DIR="$DATA_DIR/services"
  CONFIG_DIR="$CONTROL_DECK_ROOT/config"
fi
mkdir -p "$DATA_DIR" "$UNIT_DIR" "$CONFIG_DIR"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
(cd "$REPO_ROOT/backend" && "$VENV/bin/python" -m app.database.backup_archive "$ARCHIVE" "$TMP") \
  || { echo "不正または安全上限を超えたバックアップ形式です" >&2; exit 1; }
SRC="$TMP/control-deck-backup"
[ -d "$SRC" ] || { echo "不正なバックアップ形式です" >&2; exit 1; }

echo "== リストア内容 =="
cat "$SRC/MANIFEST.txt" 2>/dev/null || true
echo ""
read -rp "既存のデータを上書きします。続行しますか？ [y/N] " ans
[ "$ans" = "y" ] || [ "$ans" = "Y" ] || { echo "中止しました"; exit 0; }

# Mac: この導入先の本体を止め、終わったら（失敗しても）起動し直す
if [ "$(uname -s)" = Darwin ]; then
  AGENT="$(grep -lF "<string>$CONTROL_DECK_ROOT</string>" "$HOME"/Library/LaunchAgents/com.controldeck.*.plist 2>/dev/null | xargs grep -lF "/run-web.sh</string>" 2>/dev/null | head -1 || true)"
  if [ -n "$AGENT" ] && launchctl print "gui/$(id -u)/$(basename "$AGENT" .plist)" >/dev/null 2>&1; then
    LABEL="$(basename "$AGENT" .plist)"
    trap 'launchctl bootstrap "gui/$(id -u)" "$AGENT" 2>/dev/null || true; rm -rf "$TMP"' EXIT
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    for _ in $(seq 140); do launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || break; sleep 0.5; done
  fi
  if [ -f "$DATA_DIR/control-deck.db" ] && lsof -t "$DATA_DIR/control-deck.db" >/dev/null 2>&1; then
    echo "AONEXIS が動いています。止めてから、もう一度実行してください" >&2; exit 1
  fi
fi

# 退避
SAFETY="$DATA_DIR/pre-restore-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$SAFETY"
DB_BACKEND="$(cd "$REPO_ROOT/backend" && "$VENV/bin/python" -c 'from app.config import db_url; from app.database.runtime import validate_database_url; print(validate_database_url(db_url()).get_backend_name())')"
WAS_ACTIVE=0
if [ -f "$SRC/data/control-deck.postgresql.dump" ]; then
  [ "$DB_BACKEND" = "postgresql" ] || { echo "PostgreSQL backupはPostgreSQL設定時だけ復元できます" >&2; exit 1; }
  (cd "$REPO_ROOT/backend" && "$VENV/bin/python" -m app.database.pg_tools dump "$SAFETY/control-deck.postgresql.dump") \
    || { echo "復元前PostgreSQL safety backupに失敗しました" >&2; exit 1; }
  systemctl --user is-active --quiet control-deck-web.service 2>/dev/null && WAS_ACTIVE=1
  [ "$WAS_ACTIVE" -eq 0 ] || systemctl --user stop control-deck-web.service
  if ! (cd "$REPO_ROOT/backend" && "$VENV/bin/python" -m app.database.pg_tools restore "$SRC/data/control-deck.postgresql.dump"); then
    [ "$WAS_ACTIVE" -eq 0 ] || systemctl --user start control-deck-web.service
    echo "PostgreSQL restoreに失敗しました。safety backup: $SAFETY/control-deck.postgresql.dump" >&2
    exit 1
  fi
elif [ "$DB_BACKEND" = "postgresql" ]; then
  echo "SQLite backupはPostgreSQL設定中に復元できません。先に ./deck.sh database sqlite を実行してください" >&2
  exit 1
else
  [ -f "$DATA_DIR/control-deck.db" ] && cp "$DATA_DIR/control-deck.db" "$SAFETY/" || true
fi

# 復元
if [ "$(uname -s)" = Darwin ] && [ -f "$SRC/data/control-deck.db" ]; then rm -f "$DATA_DIR"/control-deck.db-wal "$DATA_DIR"/control-deck.db-shm; fi   # 前の DB の続きを混ぜない
for item in control-deck.db secret.key rag icons; do
  [ -e "$SRC/data/$item" ] && cp -r "$SRC/data/$item" "$DATA_DIR/"
done
[ -f "$SRC/config/config.yaml" ] && cp "$SRC/config/config.yaml" "$CONFIG_DIR/"
for unit in "$SRC"/systemd/cdapp-*.service; do
  [ -e "$unit" ] && cp "$unit" "$UNIT_DIR/" 2>/dev/null || true
done
command -v systemctl >/dev/null && systemctl --user daemon-reload 2>/dev/null || true
[ "$WAS_ACTIVE" -eq 0 ] || systemctl --user start control-deck-web.service

echo "リストア完了。退避データ: $SAFETY"
[ "$(uname -s)" = Darwin ] || echo "サービスを再起動してください: ./deck.sh"
