#!/usr/bin/env bash
# リストア: backup.sh が作成した tar.gz から DB / 設定 / ユニットを復元する。
# 使用: ./deck.sh restore <アーカイブ.tar.gz>
# 注意: 既存の DB / 設定を上書きするため、事前に自動で退避コピーを取る。
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib_paths.sh"

ARCHIVE="${1:-}"
[ -n "$ARCHIVE" ] && [ -f "$ARCHIVE" ] || { echo "使用方法: ./deck.sh restore <アーカイブ.tar.gz>" >&2; exit 1; }

DATA_DIR="$(resolve_data_dir)"
UNIT_DIR="$HOME/.config/systemd/user"
[ -z "${CONTROL_DECK_ROOT:-}" ] || UNIT_DIR="$DATA_DIR/services"      # Mac の導入先
CONFIG_DIR="$(dirname "$CONFIG")"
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
start_again() {
  launchctl bootstrap "gui/$(id -u)" "$AGENT" 2>/dev/null || launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 \
    || echo "AONEXIS を起動できませんでした。次の命令で起動してください: launchctl bootstrap gui/$(id -u) \"$AGENT\"" >&2
}
if [ "$(uname -s)" = Darwin ]; then
  AGENT=""
  ROOT_XML="$(printf '%s' "$CONTROL_DECK_ROOT" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g')"      # plist の中の書き方
  for plist in "$HOME"/Library/LaunchAgents/com.controldeck.*.plist; do
    grep -qF "<string>$ROOT_XML</string>" "$plist" 2>/dev/null && grep -qF "/run-web.sh</string>" "$plist" && AGENT="$plist" && break
  done
  if [ -n "$AGENT" ] && launchctl print "gui/$(id -u)/$(basename "$AGENT" .plist)" >/dev/null 2>&1; then
    LABEL="$(basename "$AGENT" .plist)"
    trap 'start_again; rm -rf "$TMP"' EXIT
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    for _ in $(seq 140); do launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || break; sleep 0.5; done
  fi
  if [ -f "$DATA_DIR/control-deck.db" ] && lsof -t "$DATA_DIR/control-deck.db" >/dev/null 2>&1; then
    echo "AONEXIS が動いています。止めてから、もう一度実行してください" >&2; exit 1
  fi
fi

# Linux: SQLite を戻すときも、本体を止めてから置く（動いたまま置くと、前の DB の続き（-wal）が混ざる）。終わったら（失敗しても）起動し直す
WAS_ACTIVE=0
if [ "$(uname -s)" != Darwin ] && [ -f "$SRC/data/control-deck.db" ]; then
  systemctl --user is-active --quiet control-deck-web.service 2>/dev/null && WAS_ACTIVE=1
  if [ "$WAS_ACTIVE" -eq 1 ]; then
    trap 'systemctl --user start control-deck-web.service || echo "AONEXIS を起動できませんでした: systemctl --user start control-deck-web.service" >&2; rm -rf "$TMP"' EXIT
    systemctl --user stop control-deck-web.service
  fi
  if command -v lsof >/dev/null && [ -f "$DATA_DIR/control-deck.db" ] && lsof -t "$DATA_DIR/control-deck.db" >/dev/null 2>&1; then
    echo "AONEXIS が動いています。止めてから、もう一度実行してください" >&2; exit 1
  fi
fi

# 退避
SAFETY="$DATA_DIR/pre-restore-$(date +%Y%m%d-%H%M%S)"
mkdir -p -m 700 "$SAFETY"      # 鍵と設定も入る
DB_BACKEND="$(cd "$REPO_ROOT/backend" && "$VENV/bin/python" -c 'from app.config import db_url; from app.database.runtime import validate_database_url; print(validate_database_url(db_url()).get_backend_name())')"
# DB は -wal・-shm も写す（まだ本体に移っていない書き込みが -wal にだけある）
for item in "$DATA_DIR"/control-deck.db "$DATA_DIR"/control-deck.db-wal "$DATA_DIR"/control-deck.db-shm "$DATA_DIR"/secret.key "$DATA_DIR"/rag "$DATA_DIR"/icons "$CONFIG"; do
  if [ -e "$item" ]; then cp -r "$item" "$SAFETY/"; fi
done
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
fi

# 復元
if [ -f "$SRC/data/control-deck.db" ]; then
  # 置く前に検査する。壊れた写しで、今の DB を置き換えない
  CHECK="$("$VENV/bin/python" -c 'import sqlite3,sys,pathlib; c=sqlite3.connect(pathlib.Path(sys.argv[1]).resolve().as_uri()+"?mode=ro", uri=True); print(c.execute("PRAGMA quick_check").fetchone()[0])' "$SRC/data/control-deck.db" 2>/dev/null || true)"
  if [ "$CHECK" != "ok" ]; then
    echo "バックアップの中の DB が検査に通りません。何も置き換えていません（退避: ${SAFETY}）" >&2
    exit 1
  fi
  rm -f "$DATA_DIR"/control-deck.db-wal "$DATA_DIR"/control-deck.db-shm      # 前の DB の続きを混ぜない（Mac も Linux も）
fi
for item in control-deck.db secret.key rag icons; do
  [ -e "$SRC/data/$item" ] && cp -r "$SRC/data/$item" "$DATA_DIR/"
done
if [ "$(uname -s)" != Darwin ]; then
  [ -f "$SRC/config/config.yaml" ] && cp "$SRC/config/config.yaml" "$CONFIG_DIR/"
elif [ -f "$SRC/config/config.yaml" ] && ! cmp -s "$SRC/config/config.yaml" "$CONFIG"; then
  # Linux で作ったものを戻すと data の場所などが合わず、起動しなくなる
  cp "$SRC/config/config.yaml" "$SAFETY/config.from-backup.yaml"
  echo "設定は今のままにしました。バックアップの設定はここにあります: $SAFETY/config.from-backup.yaml"
fi
for unit in "$SRC"/systemd/cdapp-*.service; do
  [ -e "$unit" ] && cp "$unit" "$UNIT_DIR/" 2>/dev/null || true
done
command -v systemctl >/dev/null && systemctl --user daemon-reload 2>/dev/null || true
[ "$WAS_ACTIVE" -eq 0 ] || systemctl --user start control-deck-web.service

echo "リストア完了。退避データ: $SAFETY"
[ "$(uname -s)" = Darwin ] || [ "$WAS_ACTIVE" -eq 1 ] || echo "サービスを起動してください: ./deck.sh"
