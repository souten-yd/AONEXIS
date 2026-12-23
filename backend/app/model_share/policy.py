"""公開の方針: 一覧・除外・パスの検査・根の検査。サーバーと設定の API と hash の命令が同じ関数を使う。

除く（一覧からも取得からも）:
- どの深さでも `.` で始まるもの・`*.log`・`*.incomplete`・`*.part`・`*.tmp`・`__pycache__`・venv（pyvenv.cfg を持つディレクトリ）
- 根の直下で `_` で始まるもの
- 設定 exclude の glob（各階層の名前か、根からの相対パスに当たるもの）
- 設定 hidden（"<根の名前>/<直下の名前>" の glob）= 利用者が非公開にしたフォルダ
- 根の外へ出るシンボリックリンク・特殊ファイル

判定は、求められた文字ではなくディスク上の本当の名前で行う（`_on_disk`）。大文字と小文字・濁点の組み方を区別しない
ファイルシステム（Mac の APFS など）では、別の書き方でも同じファイルが開くので、本当の名前と違う書き方は「無い」にする。
"""
from __future__ import annotations

import fnmatch
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from app.config import REPO_ROOT, ModelShareConfig, data_dir
from app.files.service import _fold, _same_or_within
from app.platforms import host

SUFFIXES = (".log", ".incomplete", ".part", ".tmp")
LOOSE = "(root)"  # 根の直下に直に置かれたファイルの入れ物の名前


class Denied(Exception):
    """除外・根の外・存在しない。外へは区別せず 404 にする。"""


class BadPath(Exception):
    """.. ・NUL・絶対パスなど不正な形。400。"""


@dataclass(frozen=True)
class Root:
    name: str
    path: str   # 設定に書かれた絶対パス
    real: str   # realpath（根自体がシンボリックリンクなら使わない）


# ---------- 根 ----------

_FORBIDDEN_EXACT = {"/", "/home", "/root", "/mnt", "/media", "/opt", "/tmp", "/srv", "/data1tb", "/data2tb", "/Volumes", "/private/tmp"}
_FORBIDDEN_UNDER = ["/etc", "/root", "/proc", "/sys", "/dev", "/boot", "/bin", "/sbin", "/lib", "/lib64", "/usr", "/var", "/run", "/snap"]


def _forbidden_places() -> list[Path]:
    home = Path.home()
    places = [home / n for n in (".ssh", ".gnupg", ".aws", ".config", ".kube", ".docker", ".local/share/keyrings", ".password-store",
                                 *host.private_paths, *host.unshared_paths)]
    places += [Path(p) for p in _FORBIDDEN_UNDER]
    places += [data_dir(), REPO_ROOT / "config", REPO_ROOT / "backend"]
    return places


STRATA_TOKEN = "@strata"   # AONEXIS の Strata のモデルの置き場（data_dir/models/strata/models）。名前は "strata"。


def strata_dir() -> str:
    return os.path.normpath(str(data_dir() / "models" / "strata" / "models"))


def expand(path: str) -> str:
    """設定の根の表記 → 絶対パス（"@strata" だけ展開する）。"""
    return strata_dir() if path == STRATA_TOKEN else path


def validate_root(path: str) -> str:
    """公開の根にしてよいか。よければ絶対パス（正規化）を返し、だめなら ValueError（日本語の理由）。

    例外は 1 つだけ: Strata のモデルの置き場（ControlDeck の data の下）。ほかの data の下・config は断る。"""
    path = expand(str(path).strip())
    text = str(path).strip()
    if not text or "\x00" in text or not text.startswith("/"):
        raise ValueError("絶対パスで書いてください")
    norm = os.path.normpath(text)
    p = Path(norm)
    if os.path.islink(norm) or os.path.realpath(norm) != norm:
        raise ValueError("シンボリックリンクは根にできません（実体のパスを書いてください）")
    if not p.is_dir():
        raise ValueError("存在するディレクトリではありません")
    if norm == strata_dir():
        return norm      # 利用者の決定（2026-12-19）: Strata 版のモデルも共有する。この 1 か所だけ data の下を許す
    home = Path.home()
    if any(_same_or_within(p, x) and _same_or_within(x, p) for x in (home, home.parent, *map(Path, _FORBIDDEN_EXACT))):
        raise ValueError("モデルの置き場ではない場所です（/・/home・ホームなど）")
    for bad in _forbidden_places():
        try:
            b = Path(os.path.realpath(bad))
        except OSError:
            continue
        if _same_or_within(p, b):
            raise ValueError(f"秘密や設定を含みうる場所（{b}）の下は公開できません")
        if _same_or_within(b, p):
            raise ValueError(f"秘密や設定を含みうる場所（{b}）を含むので公開できません")
    return norm


def root_names(paths: list[str]) -> list[str]:
    """根の名前。基本は最後のフォルダ名。重なったら「親の名前-フォルダ名」（設定の並びだけで決まるので、存在に左右されない）。"""
    paths = [expand(p) for p in paths]
    bases = ["strata" if p == strata_dir() else os.path.basename(p.rstrip("/")) or "root" for p in paths]
    out = []
    for p, b in zip(paths, bases):
        if bases.count(b) > 1 and p != strata_dir():
            parent = os.path.basename(os.path.dirname(p.rstrip("/"))) or "root"
            out.append(f"{parent}-{b}")
        else:
            out.append(b)
    return out


def active_roots(cfg: ModelShareConfig) -> list[Root]:
    """設定の根のうち、今も有効なもの（存在・ディレクトリ・リンクでない・検査を通る）。"""
    roots: list[Root] = []
    for name, path in zip(root_names(cfg.roots), cfg.roots):
        try:
            norm = validate_root(path)
        except ValueError:
            continue
        roots.append(Root(name, norm, norm))
    return roots


# ---------- 除外の判定 ----------

def name_excluded(name: str, top_level: bool) -> bool:
    if not name or name in (".", ".."):
        return True
    if name.startswith(".") or (top_level and name.startswith("_")) or name == "__pycache__":
        return True
    return name.lower().endswith(SUFFIXES)


def name_matches(name: str, pattern: str) -> bool:
    """設定の glob に当たるか。大文字と小文字を区別しない OS では、違う書き方の設定も同じ名前に当てる（隠す側に広がるだけ）。"""
    return fnmatch.fnmatchcase(name, pattern) or (host.folds_case and fnmatch.fnmatchcase(_fold(name), _fold(pattern)))


def _excluded_parts(parts: tuple[str, ...], cfg: ModelShareConfig) -> bool:
    for i, part in enumerate(parts):
        if name_excluded(part, i == 0):
            return True
    rel = "/".join(parts)
    for pat in cfg.exclude:
        if name_matches(rel, pat) or any(name_matches(part, pat) for part in parts):
            return True
    return False


def is_hidden(root: Root, first: str, cfg: ModelShareConfig) -> bool:
    key = f"{root.name}/{first}"
    return any(name_matches(key, pat) for pat in cfg.hidden)


def _is_venv(path: str) -> bool:
    return os.path.exists(os.path.join(path, "pyvenv.cfg"))


def parts_visible(root: Root, parts: tuple[str, ...], cfg: ModelShareConfig) -> bool:
    if not parts or _excluded_parts(parts, cfg):
        return False
    return not is_hidden(root, parts[0], cfg)


# ---------- パスの検査（取得） ----------

def split_rel(segments: list[str]) -> tuple[str, ...]:
    """デコード済みの区切りを検査して返す。.. ・. ・空・NUL・/・\\ ・制御文字は BadPath。"""
    for s in segments:
        if s in ("", ".", "..") or any(c in s for c in ("\x00", "/", "\\")) or any(ord(c) < 32 or ord(c) == 127 for c in s):
            raise BadPath(s[:40])
    return tuple(segments)


def _on_disk(root: Root, parts: tuple[str, ...]) -> tuple[str, ...] | None:
    """根からの相対の、ディスク上の本当の名前。どこかが無ければ None。"""
    here, out = root.real, []
    for part in parts:
        try:
            names = os.listdir(here)
        except PermissionError:      # 名前を並べられないフォルダ。区別する OS では、開ける名前が本当の名前
            if host.folds_case:
                return None
            names = [part]
        except OSError:
            return None
        if part not in names:
            if not os.path.lexists(os.path.join(here, part)):
                return None
            part = next((n for n in names if _fold(n) == _fold(part)), "")
            if not part:
                return None
        out.append(part)
        here = os.path.join(here, part)
    return tuple(out)


def _real_parts(root: Root, real: str) -> tuple[str, ...] | None:
    """realpath → 根からの相対の本当の名前。根の外・根そのもの・無いものは None。"""
    rel = os.path.relpath(real, root.real)
    if rel.startswith("..") or os.path.isabs(rel):
        return None
    return _on_disk(root, tuple(rel.split(os.sep)))


def resolve_file(roots: list[Root], root_name: str, parts: tuple[str, ...], cfg: ModelShareConfig) -> tuple[str, Root]:
    """公開してよい通常ファイルの realpath を返す。だめなら Denied（存在しないのも同じ）。"""
    root = next((r for r in roots if r.name == root_name), None)
    if root is None or not parts_visible(root, parts, cfg) or _on_disk(root, parts) != parts:
        raise Denied()
    for i in range(1, len(parts)):  # 途中のディレクトリに venv があれば出さない
        if _is_venv(os.path.join(root.real, *parts[:i])):
            raise Denied()
    candidate = os.path.join(root.real, *parts)
    real = os.path.realpath(candidate)
    rparts = _real_parts(root, real)
    if rparts is None:
        raise Denied()
    if rparts != parts:   # 根の中を指すリンク: 行き先も除外に当たらないこと
        if not parts_visible(root, rparts, cfg):
            raise Denied()
        for i in range(1, len(rparts)):
            if _is_venv(os.path.join(root.real, *rparts[:i])):
                raise Denied()
    try:
        st = os.stat(real)
    except OSError:
        raise Denied() from None
    if not stat.S_ISREG(st.st_mode):
        raise Denied()
    return real, root


def resolve_any(roots: list[Root], spec: str, cfg: ModelShareConfig) -> tuple[Root, tuple[str, ...]]:
    """hash の命令用。絶対パスか「根の名前/相対」から (根, 相対の区切り) を出す。"""
    if spec.startswith("/"):
        real = os.path.realpath(spec)
        for r in roots:
            parts = _real_parts(r, real)
            if parts:
                return r, parts
        raise Denied()
    first, _, rest = spec.partition("/")
    root = next((r for r in roots if r.name == first), None)
    if root is None or not rest:
        raise Denied()
    return root, split_rel(rest.split("/"))


# ---------- 一覧 ----------

def _link_shown(root: Root, real: str, first: str, cfg: ModelShareConfig) -> bool:
    """リンクを一覧に出すか。行き先が除外・venv・（first 以外の）非公開のフォルダなら、名前と大きさも出さない。"""
    parts = _real_parts(root, real)
    return (parts is not None and not _excluded_parts(parts, cfg) and (parts[0] == first or not is_hidden(root, parts[0], cfg))
            and not any(_is_venv(os.path.join(root.real, *parts[:i])) for i in range(1, len(parts))))


def _walk(root: Root, base_parts: tuple[str, ...], cfg: ModelShareConfig):
    """base 以下の公開してよい通常ファイルを (相対の区切り, size, mtime) で出す。"""
    stack = [base_parts]
    while stack:
        parts = stack.pop()
        d = os.path.join(root.real, *parts) if parts else root.real
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            cp = parts + (e.name,)
            if _excluded_parts(cp, cfg):
                continue
            try:
                if e.is_symlink():
                    real = os.path.realpath(e.path)
                    if not _link_shown(root, real, cp[0], cfg):
                        continue
                    st = os.stat(real)
                    if stat.S_ISREG(st.st_mode):
                        yield cp, st.st_size, st.st_mtime
                    continue                       # ディレクトリのリンクは辿らない（輪を作らない）
                if e.is_dir(follow_symlinks=False):
                    if _is_venv(e.path):
                        continue
                    stack.append(cp)
                elif e.is_file(follow_symlinks=False):
                    st = e.stat(follow_symlinks=False)
                    yield cp, st.st_size, st.st_mtime
            except OSError:
                continue


def list_root(root: Root, cfg: ModelShareConfig, *, with_files: bool = True, include_hidden: bool = False) -> list[dict]:
    """根の直下ごと（モデルのフォルダ。直に置かれたファイルは LOOSE）の一覧。

    include_hidden=True は設定画面用（非公開のフォルダも public:false で出す。files は付けない）。"""
    try:
        tops = sorted(os.scandir(root.real), key=lambda e: e.name)
    except OSError:
        return []
    out: list[dict] = []
    loose: list[dict] = []
    for e in tops:
        if name_excluded(e.name, True) or _excluded_parts((e.name,), cfg):
            continue
        hidden = is_hidden(root, e.name, cfg)
        if hidden and not include_hidden:
            continue
        try:
            if e.is_symlink():
                rel = os.path.relpath(os.path.realpath(e.path), root.real)
                if rel.startswith("..") or os.path.isabs(rel):
                    continue
            isdir = e.is_dir()
        except OSError:
            continue
        if isdir and not e.is_symlink():
            if _is_venv(e.path):
                continue
            files = [{"path": "/".join(p), "size": s, "mtime": m} for p, s, m in _walk(root, (e.name,), cfg)]
            files.sort(key=lambda f: f["path"])
            item = {"name": e.name, "size": sum(f["size"] for f in files), "file_count": len(files), "public": not hidden}
            if with_files and not hidden:
                item["files"] = files
            out.append(item)
        elif not isdir:
            for p, s, m in _walk_single(root, e.name, cfg):
                loose.append({"path": p, "size": s, "mtime": m, "hidden": hidden})
    pub_loose = [{k: v for k, v in f.items() if k != "hidden"} for f in loose if not f["hidden"]]
    if pub_loose:
        item = {"name": LOOSE, "size": sum(f["size"] for f in pub_loose), "file_count": len(pub_loose), "public": True}
        if with_files:
            item["files"] = pub_loose
        out.append(item)
    return out


def _walk_single(root: Root, name: str, cfg: ModelShareConfig):
    for cp, s, m in _walk_file(root, name, cfg):
        yield "/".join(cp), s, m


def _walk_file(root: Root, name: str, cfg: ModelShareConfig):
    path = os.path.join(root.real, name)
    try:
        real = os.path.realpath(path)
        if os.path.islink(path) and not _link_shown(root, real, name, cfg):
            return
        st = os.stat(real)
        if stat.S_ISREG(st.st_mode):
            yield (name,), st.st_size, st.st_mtime
    except OSError:
        return
