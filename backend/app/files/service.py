"""ファイルマネージャーのサービス層。

すべてのパスは realpath 正規化 + 許可ルート検証（symlink 脱出防止）を通す。
拒否リスト（~/.ssh 等）は許可ルート内でもブロックする。
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
import time
import unicodedata
import uuid
from pathlib import Path

from app.config import REPO_ROOT, codedev_dir, config_path, data_dir, get_config, install_root
from app.platforms import host
from app.security.paths import is_within, normalize


class FileAccessError(PermissionError):
    pass


# 読むのも書くのも拒否（秘密・認証情報・署名鍵）。ホームからの相対。2026-11-29 安全の監査 3
_SECRET_RELATIVE = (
    ".ssh", ".gnupg", ".pki", ".mozilla", ".keys", ".claude", ".claude.json", ".codex", ".gemini",
    ".aws", ".kube", ".docker", ".azure", ".npmrc", ".netrc", ".pypirc", ".git-credentials", ".bash_history",
    ".cargo/credentials", ".cargo/credentials.toml", ".local/share/keyrings", ".local/share/opencode/auth.json",
    ".local/share/opencode/mcp-auth.json", ".opencode/auth.json",
    ".config/gh", ".config/git/credentials", ".config/gcloud", ".config/sonicforge/release",
    ".config/google-chrome", ".config/google-chrome-for-testing", ".config/google-chrome-headless", ".config/chromium",
    ".config/BraveSoftware", ".config/microsoft-edge", ".config/opera", ".config/vivaldi", ".config/Code/User/globalStorage",
    ".config/opencode/auth.json", ".config/containers/auth.json", ".local/share/containers/auth.json",
)
# 書くのだけ拒否（本番の起動設定・ログイン時に動くもの）。書けると再起動後に任意のコードが動く
_WRITE_ONLY_RELATIVE = (
    ".config/systemd", ".config/autostart", ".config/environment.d", ".config/fish", ".bashrc", ".bash_profile",
    ".bash_login", ".bash_logout", ".profile", ".zshrc", ".zprofile", ".zshenv", ".xsession", ".xinitrc",
    ".config/git", ".gitconfig", ".local/bin", ".local/share/applications", ".local/share/systemd",
    # 次に端末か CLI を開いたときに読まれる物: tmux・シェルの残りの設定・その設定がよく読み込む物・PATH に入る場所・OpenCode の設定とプラグイン
    ".tmux.conf", ".tmux", ".config/tmux", ".zlogin", ".zlogout", ".config/zsh", ".oh-my-zsh", ".bash_aliases", ".inputrc",
    ".cargo/env", ".cargo/bin", ".nvm", "bin", ".config/opencode", ".opencode", ".zsh", ".p10k.zsh", ".fzf.zsh", ".fzf.bash",
    ".vimrc", ".vim", ".config/nvim", ".config/mise", "go/bin", ".bun/bin", ".deno/bin", ".volta", ".npm-global",
)
# data ディレクトリの鍵・秘密の保存庫
_DATA_SECRET_NAMES = (
    "secret.key", "addon-token.key", "grd-tls.key", "grd-tls.crt", "control-deck.db", "control-deck.db-wal", "control-deck.db-shm",
    "cloud-providers.json", "llm-gateway.json", "opencode-zen.json", "secret-previous.key", "standby", "standby.json",
)
# 上のうち、環境変数で場所を変えられるもの（変数, その中の名前）。本体と CLI は、変えた先を読む
_SECRET_BY_ENV = (("CLAUDE_CONFIG_DIR", ""), ("CODEX_HOME", ""), ("GH_CONFIG_DIR", ""), ("XDG_CONFIG_HOME", "gh"))
# data の中で、data を含むルート（ホームなど）から開いてよい所。秘密・守る資料・動くもの（起動の指示書・実行環境）が入らない、
# 大きな成果物とモデルの置き場だけ。ここに無い所は断るので、新しい秘密の置き場を足しても、そのままでは読めない
_DATA_OPEN = ("models", "archives", "workflow-artifacts", "ai-commander/team-outputs")


# 書くのだけ拒否: 本番が動いている checkout と、そのリリース置き場（data_dir の親の下）。書けると再起動・自動更新の後に
# 任意のコードが動き、自動更新の差分も壊れる。読むのは可（調べ・差分の確認のため）。
_CHECKOUT_WRITE_ONLY = ("app-strata", "app-latest")


def mount_roots() -> list[Path]:
    """データディスクの根（/data1tb・/data2tb）のうち、いま存在するもの。無ければ出さない。"""
    roots: list[Path] = []
    for raw in get_config().files.mount_roots:
        path = normalize(raw)
        if path.is_dir() and path not in roots:
            roots.append(path)
    return roots


def _data_dir_resolved() -> Path:
    return normalize(str(data_dir()))


def _fold(path: Path | str) -> str:
    """大文字と小文字・濁点の組み方をそろえた書き方。"""
    return unicodedata.normalize("NFD", str(path)).casefold()


def _same_or_within(target: Path, root: Path) -> bool:
    """同じ場所か、その中か。大文字と小文字・濁点の組み方を区別しない OS では、別の書き方（~/.SSH など）でも同じ場所とみなす。"""
    if host.folds_case:
        target, root = Path(_fold(target)), Path(_fold(root))
    return target == root or is_within(target, root)


def _in_data_dir_unlisted(target: Path) -> bool:
    """ControlDeck の data の中で、明示のルート（設定・Add-on のライブラリ）の外か。

    data には DB・鍵・設定・守る資料（knowledge の patents・standards）・Add-on の認証情報が入る。データディスクの根
    から辿れる経路では丸ごと拒否する。Add-on のライブラリ（assets）など、data の中を指して許したルートの中だけ通す。
    ホームのように data を含むルートは、data の中を許したことにしない（_DATA_OPEN だけ開ける）。
    """
    data = _data_dir_resolved()
    if not _same_or_within(target, data):
        return False
    mounts = set(mount_roots())
    explicit = [root for root in allowed_roots() if root not in mounts and is_within(target, root)]
    if any(root != data and is_within(root, data) for root in explicit):
        return False
    return not (explicit and any(_same_or_within(target, data / name) for name in _DATA_OPEN))


def _moved_places() -> list[Path]:
    """設定で、いつもの場所の外へ移した守る資料と秘密の、いまの置き場。"""
    from app.knowledge import storage
    from app.standby.manifest import main_db

    places = [Path(os.environ[name]) / inside for name, inside in _SECRET_BY_ENV if os.environ.get(name)]
    with contextlib.suppress(ValueError):               # SQLite ではない DB は、ファイルで持たない
        places += [Path(f"{main_db()}{side}") for side in ("", "-wal", "-shm", "-journal")]
    try:
        stores = storage.moved_roots()
    except (storage.StorageError, OSError) as exc:
        raise FileAccessError("ナレッジの保存先の設定を読めないので、見せてよい場所を決められません") from exc
    users = [*allowed_roots(), *(normalize(str(place)) for place in (Path.home(), codedev_dir(), data_dir()))] if stores else []
    for store in stores:                                # 利用者の物も入る場所を、丸ごと保存先にしていたら、置き場の物だけを隠す
        shared = any(_same_or_within(root, normalize(str(store))) for root in users)
        places += storage.belongings(store) if shared else [store]
    return [place for place in places if place.is_absolute()]


def _deny_roots(*, write: bool = False) -> list[Path]:
    """拒否する場所（実体解決済み）。write=True なら書き込みだけの拒否も含む。"""
    home = Path.home()
    names = _SECRET_RELATIVE + host.private_paths + (_WRITE_ONLY_RELATIVE if write else ())
    roots = [home / name for name in names] + [data_dir() / name for name in _DATA_SECRET_NAMES] + _moved_places()
    if write:
        roots += [data_dir().parent / name for name in _CHECKOUT_WRITE_ONLY] + host.write_protected(data_dir())
    # 拒否の場所自体が symlink でも、リンク先も拒否する
    return [*roots, *{normalize(str(root)) for root in roots}]


def _database_envs(folder: Path) -> list[Path]:
    """DB の接続設定の控え（database.env.disabled-…）と一時ファイル（.database.env.…）。どれも合言葉が入る。"""
    try:
        return [Path(entry.path) for entry in os.scandir(folder) if "database.env" in entry.name.casefold()]
    except OSError:
        return []


_SHARED_PREFIXES = ("/", "/usr", "/usr/local", "/opt/homebrew", "/opt/local")
_INSTALLED = ("venv", "python", "tools", "bin", "run", "config", "env.sh")


def _without_home(place: Path) -> list[Path]:
    """place。中にホーム（利用者が Files で使う場所。Mac の本番は run/home）があれば、その隣だけ。"""
    if not _same_or_within(Path.home(), place):
        return [place]
    with contextlib.suppress(OSError):
        return [Path(entry.path) for entry in os.scandir(place) if not _same_or_within(Path.home(), Path(entry.path))]
    return []


def _own_programs() -> list[Path]:
    """本体が実際に使うプログラムの場所。書けると、git の認証や次の起動で動く。隣にあるだけの利用者のフォルダは入れない。"""
    places = [Path.home() / "ControlDeck" / "bin", Path(sys.executable), normalize(sys.executable)]
    for prefix in {Path(sys.prefix), Path(sys.base_prefix)}:
        if str(prefix) in _SHARED_PREFIXES or any(_same_or_within(place, prefix) for place in (Path.home(), data_dir(), REPO_ROOT)):
            places.append(Path(os.__file__).parent)         # OS や、ほかの物も入る場所の Python は、標準の部品だけ
        else:
            places.append(prefix)
    root = install_root()
    if root is not None:
        places += [part for name in _INSTALLED for part in _without_home(root / name)]
    gh = shutil.which("gh")
    for _step in range(10):                                 # リンクの途中も
        if not gh:
            break
        places.append(Path(gh))
        gh = os.path.join(os.path.dirname(gh), os.readlink(gh)) if os.path.islink(gh) else ""
    return places


def _own_deny_roots(*, write: bool = False) -> list[Path]:
    """Files だけの拒否の場所。_deny_roots に、動いている本体の秘密を足す（箱に見せる場所の検査は _deny_roots を使う）。"""
    roots = [REPO_ROOT / "backups", data_dir() / "knowledge"]       # DB と鍵のバックアップ・守る資料（data の中を許可ルートにしていても）
    config = config_path()
    for folder in {REPO_ROOT / "config", *([config.parent] if config is not None else [])}:
        roots += [folder / "database.env", *_database_envs(folder)]             # DB の合言葉。まだ無くても、作らせない
    if write:
        roots += _own_programs()
    if write and config is not None:
        roots.append(config)                    # 書けると、許可ルートそのものを広げられる
    return [*_deny_roots(write=write), *roots, *(normalize(str(root)) for root in roots)]


def _check_denied(candidates: list[Path], *, write: bool) -> None:
    for target in candidates:
        if _in_data_dir_unlisted(target):
            raise FileAccessError(f"アクセスが拒否されています（AONEXIS の data）: {target}")
    for deny in _own_deny_roots(write=write):
        for target in candidates:
            if _same_or_within(target, deny):
                raise FileAccessError(f"アクセスが拒否されています: {target}")


def denied_inside(folder: Path, *, write: bool = False, existing: bool = True) -> list[Path]:
    """フォルダの中にある、いま在る拒否の場所（existing=False なら、まだ無い物も）。中身をまとめて扱う前に見る。"""
    inside = {root for root in [_data_dir_resolved(), *_own_deny_roots(write=write)]
              if root != folder and _same_or_within(root, folder) and (not existing or os.path.lexists(root))}
    return sorted(inside, key=str)


def resolve_tree(path: str, *, write: bool = False) -> Path:
    """中身ごと写す・動かす・消す・固める対象の検証。拒否の場所を中に含むフォルダも断る。

    入口のパスだけを見ると、`~/.config` を別の所へ写す・data の名前を変えるだけで、中の秘密が拒否の外へ出る。
    """
    resolved = resolve(path, write=write)
    if resolved.is_dir() and not resolved.is_symlink():
        inside = denied_inside(resolved, write=write)
        if inside:
            raise FileAccessError(f"アクセスが拒否されている場所を中に含むため、まとめて扱えません: {inside[0]}")
    return resolved


def check_landing(src: Path, dst: Path) -> None:
    """フォルダを置いた結果、書けない場所の物ができるなら断る（まだ無い置き場を、別の名前で作ってから置く形）。"""
    if src.is_dir() and not src.is_symlink():
        for place in denied_inside(dst, write=True, existing=False):
            if os.path.lexists(src.joinpath(*place.parts[len(dst.parts):])):
                raise FileAccessError(f"アクセスが拒否されている場所の物ができるため、置けません: {place}")


def addon_libraries() -> list[tuple[str, Path]]:
    """導入済みAdd-onが生成物を置く場所を (ID, パス) で返す。

    MediaForgeもSonicForgeも、作ったものをfeature-dataの下へ置く。開けるのは
    assetsの下だけにする。feature-dataごと開けると、モデルの重み・実行状態・
    credentials.jsonまで一緒に読めてしまう。置き場の形は版で変わるので両方見る。

    導入されていないAdd-onの置き場は返さない。アンインストール後に残った
    ディレクトリまで開けたままにしないため。
    """
    from app.addons import registry

    base = data_dir() / "feature-data"
    if not base.is_dir():
        return []
    rows: list[tuple[str, Path]] = []
    for addon_id in sorted(registry.installed_ids()):
        for candidate in (base / addon_id / "data" / "assets", base / addon_id / "assets"):
            if candidate.is_dir():
                rows.append((addon_id, candidate.resolve()))
                break
    return rows


def addon_library_roots() -> list[Path]:
    return [path for _, path in addon_libraries()]


def allowed_roots() -> list[Path]:
    roots = [normalize(r) for r in get_config().files.allowed_roots] + addon_library_roots()
    models = host.model_dir(data_dir())          # OS が決めたモデルの置き場所（作ってあるときだけ）
    if models is not None and models.is_dir() and normalize(str(models)) not in roots:
        roots.append(normalize(str(models)))
    return roots + [m for m in mount_roots() if m not in roots]


def presets() -> list[dict]:
    """ファイルマネージャーの開始位置。

    許可ルートを全部並べると、モデル置き場やリポジトリ本体まで毎回選択肢に出て
    携帯では読めない。普段開く置き場（CodeDEVと導入済みAdd-onのライブラリ）だけを
    出す。許可ルート自体は絞らないので、ここに無い場所へもパス指定では届く。
    """
    from app.addons import registry

    roots = allowed_roots()
    rows: list[dict] = []
    codedev = codedev_dir().resolve()
    if any(is_within(codedev, root) for root in roots):
        rows.append({"id": "codedev", "label": "CodeDEV", "path": str(codedev)})
    names = {manifest.id: manifest.name for manifest, _ in registry.manifests()}
    for addon_id, library in addon_libraries():
        rows.append({
            "id": addon_id,
            "label": f"{names.get(addon_id, addon_id)} ライブラリ",
            "path": str(library),
        })
    # データディスクの根。許可ルートに入っているものだけ（あれば選べる・無ければ出さない）。
    allowed = set(roots)
    for mount in mount_roots():
        if mount in allowed:
            rows.append({"id": f"mount:{mount}", "label": str(mount), "path": str(mount)})
    # CodeDEVもAdd-onも無い環境（テスト用configなど）で選択肢を空にしない。
    return rows or [{"id": str(root), "label": root.name or str(root), "path": str(root)} for root in roots]


def resolve(path: str, *, must_exist: bool = True, write: bool | None = None) -> Path:
    """パスを検証して返す。新規作成対象は親ディレクトリで検証する。

    write=True（既定は新規作成のとき True）なら、書き込みだけ拒否する場所（systemd の unit など）も拒否する。
    拒否の判定は実体解決（symlink・..）の後で、末尾が symlink ならそのリンク先でも行う。
    """
    if write is None:
        write = not must_exist
    roots = allowed_roots()
    if not roots:
        raise FileAccessError("ファイルアクセスが設定されていません（files.allowed_roots が空です）")
    p = Path(path).expanduser()
    if not p.is_absolute():
        raise FileAccessError("絶対パスで指定してください")
    if must_exist:
        resolved = normalize(str(p))
        if not resolved.exists():
            raise FileNotFoundError(f"存在しません: {path}")
    else:
        # 新規パス: 親を実体解決し、ファイル名を連結（ファイル名に .. を含めない）
        if p.name in ("", ".", ".."):
            raise FileAccessError("不正なファイル名です")
        resolved = normalize(str(p.parent)) / p.name
    if not any(is_within(resolved, root) for root in roots):
        raise FileAccessError(f"許可されたディレクトリの外です: {resolved}")
    candidates = [resolved]
    if os.path.lexists(resolved):
        candidates.append(normalize(str(resolved)))     # 末尾が symlink なら、リンク先も検査する
        if not any(is_within(candidates[-1], root) for root in roots):
            raise FileAccessError(f"許可されたディレクトリの外です: {candidates[-1]}")
    _check_denied(candidates, write=write)
    return resolved


def list_dir(path: str) -> dict:
    d = resolve(path)
    if not d.is_dir():
        raise NotADirectoryError(f"ディレクトリではありません: {path}")
    entries = []
    for child in d.iterdir():
        try:
            st = child.lstat()
            is_dir = child.is_dir()
            entries.append(
                {
                    "name": child.name,
                    "path": str(child),
                    "is_dir": is_dir,
                    "is_symlink": child.is_symlink(),
                    "size": 0 if is_dir else st.st_size,
                    "mtime": st.st_mtime,
                    "hidden": child.name.startswith("."),
                }
            )
        except OSError:
            continue
    entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
    return {"path": str(d), "entries": entries}


TEXT_MAX_BYTES = 5 * 1024 * 1024


def read_text(path: str) -> str:
    p = resolve(path)
    if p.stat().st_size > TEXT_MAX_BYTES:
        raise FileAccessError("ファイルが大きすぎます（テキスト編集は 5MB まで）")
    return p.read_text(encoding="utf-8", errors="replace")


def write_text(path: str, content: str) -> None:
    p = resolve(path, must_exist=False)
    if p.exists() and p.is_dir():
        raise IsADirectoryError(f"ディレクトリです: {path}")
    p.write_text(content, encoding="utf-8")


def make_directory(path: str) -> None:
    p = resolve(path, must_exist=False)
    p.mkdir(parents=False, exist_ok=False)


def rename(path: str, new_name: str) -> str:
    if "/" in new_name or new_name in ("", ".", ".."):
        raise FileAccessError("不正な名前です")
    src = resolve_tree(path, write=True)
    dst = resolve(str(src.parent / new_name), must_exist=False)
    # 大文字と小文字だけの変更。名前も見る（同じ中身を指す別の名前＝ハードリンクは、別のファイルとして断る）
    only_case = host.folds_case and dst.name != src.name and _fold(dst.name) == _fold(src.name) and dst.exists() and dst.samefile(src)
    if dst.exists() and not only_case:
        raise FileExistsError(f"既に存在します: {new_name}")
    check_landing(src, dst)
    src.rename(dst)
    return str(dst)


def copy(src_path: str, dst_dir: str) -> str:
    src = resolve_tree(src_path)
    dst_parent = resolve(dst_dir, write=True)
    if not dst_parent.is_dir():
        raise NotADirectoryError(f"コピー先がディレクトリではありません: {dst_dir}")
    dst = resolve(str(dst_parent / src.name), must_exist=False)
    if dst.exists():
        raise FileExistsError(f"コピー先に既に存在します: {src.name}")
    check_landing(src, dst)
    if src.is_dir():
        if _same_or_within(dst, src):
            raise FileAccessError("フォルダを自身の中へコピーできません")
        shutil.copytree(src, dst, symlinks=True)
    else:
        shutil.copy2(src, dst)
    return str(dst)


def move(src_path: str, dst_dir: str) -> str:
    src = resolve_tree(src_path, write=True)
    dst_parent = resolve(dst_dir, write=True)
    if not dst_parent.is_dir():
        raise NotADirectoryError(f"移動先がディレクトリではありません: {dst_dir}")
    dst = resolve(str(dst_parent / src.name), must_exist=False)
    if dst.exists():
        raise FileExistsError(f"移動先に既に存在します: {src.name}")
    check_landing(src, dst)
    if src.is_dir() and _same_or_within(dst, src):
        raise FileAccessError("フォルダを自身の中へ移動できません")
    shutil.move(str(src), str(dst))
    return str(dst)


def delete(path: str) -> None:
    p = resolve_tree(path, write=True)
    if any(p == root for root in allowed_roots()):
        raise FileAccessError("許可ルート自体は削除できません")
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p)
    else:
        p.unlink()


def _trash_root() -> Path:
    root = (data_dir() / "trash").resolve()
    (root / "items").mkdir(parents=True, exist_ok=True)
    (root / "meta").mkdir(parents=True, exist_ok=True)
    return root


def _safe_id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as e:
        raise FileAccessError("不正なIDです") from e


def _trash_meta(item_id: str) -> tuple[Path, dict]:
    safe = _safe_id(item_id)
    path = _trash_root() / "meta" / f"{safe}.json"
    if not path.is_file():
        raise FileNotFoundError("ごみ箱の項目が見つかりません")
    try:
        return path, json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise FileAccessError("ごみ箱メタデータが壊れています") from e


def move_to_trash(path: str, owner_user_id: int) -> dict:
    src = resolve_tree(path, write=True)
    if any(src == root for root in allowed_roots()):
        raise FileAccessError("許可ルート自体は削除できません")
    item_id = str(uuid.uuid4())
    root = _trash_root()
    stored = root / "items" / item_id
    st = src.stat()
    meta = {
        "id": item_id, "name": src.name, "original_path": str(src),
        "is_dir": src.is_dir(), "size": st.st_size if src.is_file() else 0,
        "deleted_at": time.time(), "owner_user_id": owner_user_id,
    }
    shutil.move(str(src), str(stored))
    try:
        (root / "meta" / f"{item_id}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    except OSError:
        shutil.move(str(stored), str(src))
        raise
    enforce_trash_limits()
    return meta


def list_trash(owner_user_id: int) -> list[dict]:
    purge_expired_trash()
    rows = []
    for path in (_trash_root() / "meta").glob("*.json"):
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
            if meta.get("owner_user_id") == owner_user_id and (_trash_root() / "items" / meta["id"]).exists():
                rows.append(meta)
        except (OSError, json.JSONDecodeError, KeyError):
            continue
    return sorted(rows, key=lambda x: x["deleted_at"], reverse=True)


def restore_trash(item_id: str, owner_user_id: int) -> str:
    meta_path, meta = _trash_meta(item_id)
    if meta.get("owner_user_id") != owner_user_id:
        raise FileNotFoundError("ごみ箱の項目が見つかりません")
    dst = resolve(meta["original_path"], must_exist=False)
    if dst.exists():
        raise FileExistsError(f"復元先に既に存在します: {dst}")
    if not dst.parent.is_dir():
        raise FileNotFoundError(f"復元先フォルダが存在しません: {dst.parent}")
    stored = _trash_root() / "items" / _safe_id(item_id)
    if not stored.exists():
        raise FileNotFoundError("ごみ箱の実体が見つかりません")
    shutil.move(str(stored), str(dst))
    meta_path.unlink(missing_ok=True)
    return str(dst)


def delete_trash(item_id: str, owner_user_id: int) -> None:
    meta_path, meta = _trash_meta(item_id)
    if meta.get("owner_user_id") != owner_user_id:
        raise FileNotFoundError("ごみ箱の項目が見つかりません")
    stored = _trash_root() / "items" / _safe_id(item_id)
    if stored.is_dir() and not stored.is_symlink():
        shutil.rmtree(stored)
    else:
        stored.unlink(missing_ok=True)
    meta_path.unlink(missing_ok=True)


def empty_trash(owner_user_id: int) -> int:
    rows = list_trash(owner_user_id)
    for row in rows:
        delete_trash(row["id"], owner_user_id)
    return len(rows)


def purge_expired_trash() -> int:
    cutoff = time.time() - get_config().files.trash_retention_days * 86400
    removed = 0
    for path in (_trash_root() / "meta").glob("*.json"):
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
            if float(meta.get("deleted_at", 0)) >= cutoff:
                continue
            stored = _trash_root() / "items" / _safe_id(meta["id"])
            if stored.is_dir() and not stored.is_symlink():
                shutil.rmtree(stored)
            else:
                stored.unlink(missing_ok=True)
            path.unlink(missing_ok=True)
            removed += 1
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            continue
    return removed


def enforce_trash_limits() -> None:
    limit = get_config().files.trash_max_size_gb * 1024**3
    records: list[tuple[float, Path, Path, int]] = []
    total = 0
    for meta_path in (_trash_root() / "meta").glob("*.json"):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            stored = _trash_root() / "items" / _safe_id(meta["id"])
            size = stored.stat().st_size if stored.is_file() else sum(p.stat().st_size for p in stored.rglob("*") if p.is_file())
            records.append((float(meta["deleted_at"]), meta_path, stored, size))
            total += size
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            continue
    for _, meta_path, stored, size in sorted(records):
        if total <= limit:
            break
        if stored.is_dir() and not stored.is_symlink():
            shutil.rmtree(stored)
        else:
            stored.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
        total -= size


def _uploads_root() -> Path:
    root = (data_dir() / "uploads").resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def sweep_uploads(max_age: float) -> int:
    """送りかけのまま残った預かり（<id>.part と <id>.json）を消す。続きを送ると .part の時刻が新しくなるので、動いている物は残る。"""
    root, cutoff, removed = _uploads_root(), time.time() - max_age, 0
    for part in root.glob("*.part"):
        try:
            if part.is_symlink() or not part.is_file() or part.stat().st_mtime >= cutoff:
                continue
            part.unlink()
            part.with_suffix(".json").unlink(missing_ok=True)
            removed += 1
        except OSError:
            continue
    for meta in root.glob("*.json"):       # 本体だけ先に消えた添え書き
        try:
            if meta.is_file() and not meta.with_suffix(".part").exists() and meta.stat().st_mtime < cutoff:
                meta.unlink()
        except OSError:
            continue
    return removed


def create_upload(directory: str, filename: str, size: int, overwrite: bool, owner_user_id: int) -> dict:
    name = Path(filename).name
    if not name or name in (".", ".."):
        raise FileAccessError("不正なファイル名です")
    maximum = get_config().files.max_upload_size_gb * 1024**3
    if size < 0 or size > maximum:
        raise FileAccessError("アップロードサイズ上限を超えました")
    dst = resolve(str(Path(directory) / name), must_exist=False)
    if dst.exists() and not overwrite:
        raise FileExistsError(f"既に存在します: {name}")
    from app.maintenance.service import DiskTight, require_room

    try:
        require_room("アップロード", _uploads_root())
    except DiskTight as exc:
        raise FileAccessError(exc.strerror) from exc
    upload_id = str(uuid.uuid4())
    meta = {"id": upload_id, "destination": str(dst), "name": name, "size": size,
            "overwrite": overwrite, "owner_user_id": owner_user_id, "created_at": time.time()}
    root = _uploads_root()
    (root / f"{upload_id}.part").touch()
    (root / f"{upload_id}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return {**meta, "received": 0}


def upload_meta(upload_id: str, owner_user_id: int) -> tuple[Path, Path, dict]:
    safe = _safe_id(upload_id)
    root = _uploads_root()
    meta_path, part = root / f"{safe}.json", root / f"{safe}.part"
    if not meta_path.is_file() or not part.is_file():
        raise FileNotFoundError("アップロードが見つかりません")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if meta.get("owner_user_id") != owner_user_id:
        raise FileNotFoundError("アップロードが見つかりません")
    return meta_path, part, {**meta, "received": part.stat().st_size}


def append_upload(upload_id: str, owner_user_id: int, offset: int, chunk: bytes) -> dict:
    _, part, meta = upload_meta(upload_id, owner_user_id)
    if offset != meta["received"]:
        raise FileAccessError(f"offset が一致しません（期待値 {meta['received']}）")
    if len(chunk) > 8 * 1024 * 1024 or offset + len(chunk) > meta["size"]:
        raise FileAccessError("チャンクサイズまたは合計サイズが不正です")
    with part.open("ab") as f:
        f.write(chunk)
        f.flush()
        os.fsync(f.fileno())
    return {**meta, "received": offset + len(chunk)}


def complete_upload(upload_id: str, owner_user_id: int) -> dict:
    meta_path, part, meta = upload_meta(upload_id, owner_user_id)
    if meta["received"] != meta["size"]:
        raise FileAccessError(f"アップロードが未完了です（{meta['received']} / {meta['size']} bytes）")
    dst = resolve(meta["destination"], must_exist=False)
    if dst.exists() and not meta["overwrite"]:
        raise FileExistsError(f"既に存在します: {dst.name}")
    os.replace(part, dst)
    meta_path.unlink(missing_ok=True)
    return {"path": str(dst), "size": meta["size"]}


def cancel_upload(upload_id: str, owner_user_id: int) -> None:
    meta_path, part, _ = upload_meta(upload_id, owner_user_id)
    part.unlink(missing_ok=True)
    meta_path.unlink(missing_ok=True)
