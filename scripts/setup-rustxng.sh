#!/usr/bin/env bash
# ============================================================
# RustXNG（SearXNG と同じ形で答える検索エンジン）を導入し、AONEXIS の管理アプリとして登録する。
#
#   scripts/setup-rustxng.sh     導入（何度実行してもよい。正しい版が入っていれば取得しない）
#
# - 版と SHA-256 は下の表に固定。公式の Release の実行ファイルを受け取り、照合が合ったときだけ書き出す（合わなければ何も残さない）
# - 版を上げるときは、表と backend/app/features/registry.py の "pinned" を一緒に直す
# - 導入先: ~/.local/share/rustxng（rustxng / rustxng.toml / VERSION / run.sh）
# - 待受: 127.0.0.1:29483（この機械からだけ）。起動・停止は AONEXIS が検索のときに行う
# - RustXNG の自分自身の更新（--update）は使わない
# ============================================================
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/lib_paths.sh"
INSTALL_DIR="$HOME/.local/share/rustxng"
BIN="$INSTALL_DIR/rustxng"
VERSION="1.4.1"
RELEASE="https://github.com/RustXNG/RustXNG/releases/download"

info() { echo -e "\033[36m[rustxng]\033[0m $*"; }
die()  { echo -e "\033[31m[rustxng] エラー:\033[0m $*" >&2; exit 1; }

case "$(uname -s)-$(uname -m)" in
  Darwin-arm64)  TARGET=aarch64-apple-darwin;      SHA256=1f24e1f917931ede11799668408db34c689402a8fc5cbfa2a15350f98a5e4092 ;;
  Darwin-x86_64) TARGET=x86_64-apple-darwin;       SHA256=8a63dbeaef836ec21a933cad7af45b925c9f5060e05f1a92c1705f7c588b072d ;;
  Linux-x86_64)  TARGET=x86_64-unknown-linux-musl; SHA256=d1e711404fc03f0cbdbfd7c6f2b6090614655132fbc660a6fdfa6607700623c1 ;;
  Linux-aarch64) TARGET=aarch64-unknown-linux-gnu; SHA256=02b0ff2d680d6be9ebf836608f79a6531fddf2353d9d8f8c30d2e5f9547afeff ;;
  *) die "この機械（$(uname -s) $(uname -m)）用の RustXNG はありません" ;;
esac
[ -x "$VENV/bin/python" ] || die "AONEXIS の Python が見つかりません（$VENV）。先に AONEXIS を導入してください"

# 標準入力の中身を照合し、合ったときだけ実行ファイルとして置く
PLACE='
import hashlib, os, sys
want, path = sys.argv[1:]
data = sys.stdin.buffer.read()
if hashlib.sha256(data).hexdigest() != want:
    sys.exit(f"SHA-256 が合いません（受け取った {len(data)} バイトは捨てました）")
with open(path + ".new", "wb") as out:
    out.write(data)
os.chmod(path + ".new", 0o755)
os.replace(path + ".new", path)
'
SAME='
import hashlib, pathlib, sys
path = pathlib.Path(sys.argv[2])
sys.exit(0 if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == sys.argv[1] else 1)
'

# ---- 1. 実行ファイル ----
mkdir -p "$INSTALL_DIR"
if "$VENV/bin/python" -I -c "$SAME" "$SHA256" "$BIN"; then
  info "v${VERSION} は導入済みです（取得しません）"
else
  command -v curl >/dev/null || die "curl が必要です"
  info "v${VERSION} を公式の Release から取得します（${TARGET}）"
  curl -fsSL --proto '=https' --proto-redir '=https' --connect-timeout 20 --max-time 900 \
    "$RELEASE/v${VERSION}/rustxng-v${VERSION}-${TARGET}" | "$VENV/bin/python" -I -c "$PLACE" "$SHA256" "$BIN" \
    || die "導入していません。取得できなかったか、SHA-256 が公式の版と合いませんでした"
fi
echo "$VERSION" > "$INSTALL_DIR/VERSION"

# ---- 2. 起動スクリプト（SEARXNG_*・RUSTXNG_* の環境変数は、設定ファイルを上書きしうるので外す） ----
cat > "$INSTALL_DIR/run.sh" <<EOF
#!/usr/bin/env bash
# AONEXIS 管理アプリから起動される RustXNG ランチャー
unset \${!SEARXNG_@} \${!RUSTXNG_@}
cd "$INSTALL_DIR"
exec "$BIN" --config "$INSTALL_DIR/rustxng.toml"
EOF
chmod +x "$INSTALL_DIR/run.sh"

# ---- 3. 設定ファイルと、AONEXIS の管理アプリの登録 ----
cd "$REPO_ROOT/backend"
"$VENV/bin/python" -c 'from app.features import rustxng; rustxng.write_config(); rustxng.register()' || die "AONEXIS に登録できませんでした"
info "完了。使うには、設定 → 機能と拡張 → 検索 → RustXNG で、検索の窓口に選びます"
