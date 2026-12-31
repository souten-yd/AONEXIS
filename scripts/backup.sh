#!/usr/bin/env bash
# バックアップ: DB / 設定 / 暗号鍵 / 管理アプリのユニット を tar.gz にまとめる（ログは入れない）。
# 手で持ち出すための平文の書庫。鍵が入るので、人に渡さない・共有の場所に置かない。
# 毎日の暗号化した写し（外付け・世代・戻す練習）は、設定 › バックアップ で合言葉を決めると始まる（backend/app/database/backup.py）。
# 使用: ./deck.sh backup [出力先ディレクトリ]（既定: repo/backups）
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib_paths.sh"
umask 077      # 暗号鍵・設定・DB が入る。書庫も、新しく作る置き場も、本人だけが読めるようにする

OUT_DIR="${1:-$REPO_ROOT/backups}"
mkdir -p "$OUT_DIR"
if [ -O "$OUT_DIR" ]; then      # 前の版が作った置き場と書庫も、本人だけが読めるようにそろえる
  # 利用者が選んだ置き場（共有のフォルダなど）は、フォルダの権限までは変えない
  [ $# -gt 0 ] || chmod 700 "$OUT_DIR"
  find "$OUT_DIR" -maxdepth 1 -type f -name 'control-deck-backup-*.tar.gz' -user "$(id -u)" -exec chmod 600 {} +
fi
STAMP="$(date +%Y%m%d-%H%M%S)"
ARCHIVE="$OUT_DIR/control-deck-backup-$STAMP.tar.gz"

DATA_DIR="$(resolve_data_dir)"
UNIT_DIR="$HOME/.config/systemd/user"
[ -z "${CONTROL_DECK_ROOT:-}" ] || UNIT_DIR="$DATA_DIR/services"      # Mac の導入先

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
STAGE="$TMP/control-deck-backup"
mkdir -p "$STAGE/data" "$STAGE/config" "$STAGE/systemd"

# DB は WAL を確定してからコピー。sqlite3 CLI に依存せず venv Python で checkpoint する。
# さらに sqlite3 の backup API で整合性のあるスナップショットを取得する。
DB_SRC="$DATA_DIR/control-deck.db"
DB_BACKEND="$(cd "$REPO_ROOT/backend" && "$VENV/bin/python" -c 'from app.config import db_url; from app.database.runtime import validate_database_url; print(validate_database_url(db_url()).get_backend_name())')"
if [ "$DB_BACKEND" = "postgresql" ]; then
  (cd "$REPO_ROOT/backend" && "$VENV/bin/python" -m app.database.pg_tools dump "$STAGE/data/control-deck.postgresql.dump") \
    || { echo "PostgreSQL backupに失敗しました（pg_dumpと接続設定を確認してください）" >&2; exit 1; }
  DB_COPIED=1
elif [ -f "$DB_SRC" ] && [ -x "$VENV/bin/python" ]; then
  # 動いている DB を cp で写すと、-wal にだけある書き込みが欠け、壊れた写しになることがある。一貫した写しを作れないときは、作らずに止まる
  "$VENV/bin/python" - "$DB_SRC" "$STAGE/data/control-deck.db" <<'PY' || { echo "DB の一貫した写しを作れませんでした。バックアップは作っていません" >&2; exit 1; }
import sqlite3, sys
src, dst = sys.argv[1], sys.argv[2]
s = sqlite3.connect(src, timeout=30)
d = sqlite3.connect(dst)
with d:
    s.backup(d)  # 一貫したオンラインバックアップ（-wal の分も入る）
ok = d.execute("PRAGMA quick_check").fetchone()[0]
d.close(); s.close()
if ok != "ok":
    sys.exit(f"写した DB が検査に通りません: {ok}")
PY
  DB_COPIED=1
elif [ -f "$DB_SRC" ]; then
  echo "Python の実行環境が無いので、DB の一貫した写しを作れません（${VENV}）。バックアップは作っていません" >&2
  exit 1
fi

# データ（暗号鍵 / RAG / アイコン）。DB は上で backup API により取得済み。ログは既定除外
for item in secret.key rag icons; do
  [ -e "$DATA_DIR/$item" ] && cp -r "$DATA_DIR/$item" "$STAGE/data/" 2>/dev/null || true
done

# 設定
[ -f "$CONFIG" ] && cp "$CONFIG" "$STAGE/config/config.yaml"

# 管理アプリの systemd ユニット
for unit in "$UNIT_DIR"/cdapp-*.service; do
  [ -e "$unit" ] && cp "$unit" "$STAGE/systemd/" 2>/dev/null || true
done

cat > "$STAGE/MANIFEST.txt" <<EOF
AONEXIS backup
created: $(date -Iseconds)
host: $(hostname)
data_dir: $DATA_DIR
database_backend: $DB_BACKEND
EOF

# macOS の tar は拡張属性を ._ の付いた別ファイルにして入れ、復元の検査がそれを断る。COPYFILE_DISABLE で止める（Linux の tar は見ない）
COPYFILE_DISABLE=1 tar -czf "$ARCHIVE" -C "$TMP" control-deck-backup
echo "バックアップを作成しました: $ARCHIVE"
echo "サイズ: $(du -h "$ARCHIVE" | cut -f1)"
