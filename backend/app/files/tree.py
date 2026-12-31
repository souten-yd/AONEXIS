"""ファイルかフォルダ 1 つを、丸ごと渡す・受け取る形（機械の間の写し。約束は docs/one-desk.md）。

渡す側（Pack）は、どこにも書き出さずに、決まった並びの tar として読ませる。中身が同じなら、どこから読んでも同じ続きになるので、切れても続きから送れる。
  1 つ目の card.json が案内（名前・数・大きさ・入れなかった物・除いた部品）、続きの data が中身（フォルダなら data/…）。
受け取る側（receive）は、入れ先の中の下の名前のフォルダへ広げ、案内と数が合ってから、上書きせずに本当の名前にする。
読む所・書く所は、どちらも Files の決まり（service.py）を通す。
"""
from __future__ import annotations

import codecs
import contextlib
import errno
import hashlib
import json
import os
import shutil
import stat
import tarfile
import threading
import time
import unicodedata
from array import array
from bisect import bisect_right
from pathlib import Path
from typing import Any, Protocol

from app.files import archives
from app.files import service as files
from app.platforms import host
from app.standby.manifest import REBUILT, rebuilt

BOX = ".aonexis-copy-"                 # 写している途中の、下の名前の頭
CARD, DATA = "card.json", "data"
CARD_LIMIT = 1024 * 1024
HEAD_LIMIT = 8 * 1024 * 1024           # 項目の見出し 1 つのために読む長さ
READ = 1024 * 1024
KEEP_SKIPPED = 50                      # 入れなかった物のうち、名前まで残す数（残りは数だけ）
KEEP_REBUILT = 20                      # 案内に出す、除いた部品の名前の数
FIND_SECONDS, FIND_FILE_LIMIT = 10.0, 4 * 1024 * 1024
FIND_SKIP = REBUILT | {".git", ".hg", ".svn", ".cache"}
_UNUSABLE = (errno.ENAMETOOLONG, errno.EILSEQ, errno.EINVAL)


class TreeError(files.FileAccessError):
    """写せない理由（そのまま利用者に見せる）。"""


class Changed(TreeError):
    pass


class Readable(Protocol):
    def read(self, size: int, /) -> bytes: ...


def _printed(path: str) -> str:
    """読めない文字を含む名前も、答えと記録に入れられる形にする。"""
    return path.encode("utf-8", "replace").decode()


class Skipped:
    """入れなかった物の控え。"""

    def __init__(self, rows: object = (), count: object = 0) -> None:
        self.rows: list[dict[str, str]] = []
        self.count = 0
        for row in rows if isinstance(rows, list) else ():
            if isinstance(row, dict):
                self.add(str(row.get("path") or ""), str(row.get("why") or ""))
        self.count = max(self.count, count if isinstance(count, int) else 0)

    def add(self, path: str, why: str) -> None:
        self.count += 1
        if len(self.rows) < KEEP_SKIPPED:
            self.rows.append({"path": _printed(path[:300]), "why": why[:100]})

    def view(self) -> dict[str, Any]:
        return {"skipped": self.rows, "skipped_count": self.count}


# ---- 場所 ----

def destination(path: str) -> Path:
    """入れ先のフォルダ。"""
    folder = files.resolve(path, write=True)
    if not folder.is_dir():
        raise NotADirectoryError(f"フォルダではありません: {path}")
    return folder


# ---- 渡す側 ----

class _Item:
    __slots__ = ("path", "name", "is_dir", "size", "mode", "mtime", "inode")

    def __init__(self, path: str, name: str, info: os.stat_result) -> None:
        self.path, self.name, self.is_dir = path, name, stat.S_ISDIR(info.st_mode)
        self.size = 0 if self.is_dir else info.st_size
        self.mode, self.mtime, self.inode = info.st_mode & 0o755 | (0o700 if self.is_dir else 0o600), info.st_mtime_ns, (info.st_dev, info.st_ino)


def _head(name: str, *, size: int, mode: int = 0o600, mtime: int = 0, is_dir: bool = False) -> bytes:
    info = tarfile.TarInfo(name)
    info.size, info.mode, info.mtime, info.type = size, mode, mtime, tarfile.DIRTYPE if is_dir else tarfile.REGTYPE
    return info.tobuf(tarfile.PAX_FORMAT, "utf-8")


def _whole(size: int) -> int:
    """tar の中で取る長さ（512 バイトの倍数）。"""
    return -(-size // tarfile.BLOCKSIZE) * tarfile.BLOCKSIZE


def _unsendable(name: str) -> str:
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return "名前の文字を読めません"
    if "\\" in name or any(ord(letter) < 32 or ord(letter) == 127 for letter in name):
        return "名前に、ほかの機械で使えない文字があります"
    return "写している途中の物です" if name.startswith(BOX) else ""


class Pack:
    """渡す物 1 つ。read(長さ, 位置) で、size バイトの tar として読む。使い終わったら close。skip_rebuilt なら、作り直せる部品のフォルダは中を見ずに除く。"""

    def __init__(self, path: str, *, skip_rebuilt: bool = False) -> None:
        top = files.resolve_tree(path)
        self.folder = top.is_dir()
        self._held: tuple[int, int] = (-1, -1)         # いま開いている項目と fd
        self._reading, self._over = threading.Lock(), False
        self._skipped = Skipped()
        self._skip_rebuilt = skip_rebuilt
        self._rebuilt: dict[str, None] = {}            # 除いたフォルダの名前（重ねない）
        self._items = self._scan(top)
        self.bytes = sum(item.size for item in self._items)
        folders = sum(item.is_dir for item in self._items)
        self.card = {"name": self._portable(top.name) or "files", "folder": self.folder, "files": len(self._items) - folders, "folders": folders,
                     "bytes": self.bytes, **self._skipped.view(), "rebuilt": list(self._rebuilt)[:KEEP_REBUILT]}
        card = json.dumps(self.card, ensure_ascii=False).encode()
        front = _head(CARD, size=len(card)) + card
        self._front = front.ljust(_whole(len(front)), b"\0")
        self._starts, self._bodies, at, seen = array("q"), array("q"), len(self._front), hashlib.sha256(self._front)
        for item in self._items:
            head = self._item_head(item)
            seen.update(head + repr((item.inode, item.mtime)).encode())
            self._starts.append(at)
            self._bodies.append(at + len(head))
            at += len(head) + _whole(item.size)
        self.size = at + 2 * tarfile.BLOCKSIZE
        self.tag = seen.hexdigest()[:32]               # 中身が変わっていないかの目印。続きから読むときに見くらべる

    @staticmethod
    def _portable(name: str) -> str:
        """Mac は濁点を分けて書いた名前も同じ名前とみなす。別の OS でも普通に打って開けるよう、合わせた書き方で渡す。"""
        return unicodedata.normalize("NFC", name) if host.folds_case else name

    def _scan(self, top: Path) -> list[_Item]:
        """親が先・名前順。リンクと特別なファイルは辿らず、入れない。"""
        items: list[_Item] = []
        total, waiting = 0, [""]
        while waiting:
            rel = waiting.pop()
            path = os.path.join(top, rel) if rel else str(top)
            try:
                info = os.lstat(path)
                is_dir = stat.S_ISDIR(info.st_mode)
                if not is_dir and not stat.S_ISREG(info.st_mode):
                    self._skipped.add(rel, "リンクです" if stat.S_ISLNK(info.st_mode) else "ふつうのファイルではありません")
                    continue
                if rel and is_dir and self._skip_rebuilt and rebuilt(path, os.path.basename(rel)):
                    self._rebuilt[self._portable(os.path.basename(rel))] = None
                    continue
                if not os.access(path, os.R_OK | (os.X_OK if is_dir else 0)):
                    raise PermissionError(errno.EACCES, path)
                names = sorted(os.listdir(path), reverse=True) if is_dir else []
            except OSError as exc:
                if not rel:
                    raise
                self._skipped.add(rel, "読めません" if isinstance(exc, PermissionError) else "写している間に無くなりました")
                continue
            items.append(_Item(path, f"{DATA}/{self._portable(rel)}" if rel else DATA, info))
            total += items[-1].size
            for name in names:
                below = f"{rel}/{name}" if rel else name
                if why := _unsendable(name):
                    self._skipped.add(below, why)
                else:
                    waiting.append(below)
            _within_limits(len(items), total)
        if not items:
            raise TreeError("ふつうのファイルかフォルダを選んでください")
        return items

    @staticmethod
    def _item_head(item: _Item) -> bytes:
        return _head(item.name + ("/" if item.is_dir else ""), size=item.size, mode=item.mode, mtime=item.mtime // 10**9, is_dir=item.is_dir)

    def read(self, size: int, offset: int) -> bytes:
        """offset から size バイト（終わりでは短い）。読んでいる間に中身が変わっていたら Changed。"""
        try:
            with self._reading:
                return self._read(size, offset)
        finally:
            if self._over:
                self.close()

    def _read(self, size: int, offset: int) -> bytes:
        out = bytearray()
        size = min(size, self.size - offset)
        while len(out) < size:
            at, want = offset + len(out), size - len(out)
            index = bisect_right(self._starts, at) - 1
            if index < 0:
                out += self._front[at:at + want]
                continue
            item, body = self._items[index], self._bodies[index]
            if at < body:
                out += self._item_head(item)[at - self._starts[index]:][:want]
            elif at < body + item.size:
                out += self._content(index, item, at - body, min(want, body + item.size - at))
            else:                                       # 512 バイトにそろえる余りと、終わりの印
                end = self._starts[index + 1] if index + 1 < len(self._starts) else self.size
                out += bytes(min(want, end - at))
        return bytes(out)

    def _content(self, index: int, item: _Item, offset: int, size: int) -> bytes:
        if self._held[0] != index:
            self._let_go()
            try:
                self._held = (index, os.open(item.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC))
            except OSError as exc:
                raise self._changed(item) from exc
            self._same(item)
        data = os.pread(self._held[1], size, offset)
        if not data:
            raise self._changed(item)
        if offset + len(data) == item.size:
            self._same(item)
        return data

    def _same(self, item: _Item) -> None:
        """見たときと同じ物か。後ろへ書き足されただけ（ログなど）なら、見たときの長さまでを渡す。"""
        now = os.fstat(self._held[1])
        if (now.st_dev, now.st_ino) != item.inode or now.st_size < item.size or now.st_size == item.size and now.st_mtime_ns != item.mtime:
            raise self._changed(item)

    @staticmethod
    def _changed(item: _Item) -> Changed:
        return Changed(f"写している間に変わりました: {os.path.basename(item.path)}。書き込みが終わってから、もう一度写してください")

    def sha256(self, stopped: Any = lambda: False) -> str:
        whole, at = hashlib.sha256(), 0
        while at < self.size and not stopped():
            data = self.read(4 * READ, at)
            whole.update(data)
            at += len(data)
        return whole.hexdigest()

    def close(self) -> None:
        """待たない。別のスレッドが読んでいる途中なら、読み終えた所で閉じる（やめたとき）。"""
        self._over = True
        if self._reading.acquire(blocking=False):
            try:
                self._let_go()
            finally:
                self._reading.release()

    def _let_go(self) -> None:
        if self._held[1] >= 0:
            os.close(self._held[1])
        self._held = (-1, -1)


def _within_limits(count: int, total: int) -> None:
    if count > archives._MAX_ENTRIES:  # noqa: SLF001
        raise TreeError(f"一度に写せるのは {archives._MAX_ENTRIES:,} 個までです。中のフォルダを分けて写してください")  # noqa: SLF001
    if total > archives._limit_bytes():  # noqa: SLF001
        raise TreeError(f"一度に写せるのは {archives._limit_bytes() // 1024**3} GB までです")  # noqa: SLF001


# ---- 受け取る側 ----

class _Bounded:
    """項目ごとに、読む長さへ上限を付ける（長さを偽った見出しで、メモリを使い切らせない）。"""

    def __init__(self, stream: Readable) -> None:
        self._stream, self.left = stream, HEAD_LIMIT

    def read(self, size: int) -> bytes:
        data = self._stream.read(size)
        self.left -= len(data)
        if self.left < 0:
            raise TreeError("届いた物の形が違います")
        return data


def unpack(stream: Readable, box: Path, *, one_file: int = 0) -> dict[str, Any]:
    """box の中へ data として広げ、案内を返す。この機械で作れない名前の物は飛ばして、案内に足す。one_file は、その大きさまでのファイル 1 つだけを受ける。"""
    bounded = _Bounded(stream)
    try:
        with tarfile.open(fileobj=bounded, mode="r|", bufsize=READ) as tar:
            card = _read_card(tar)
            if one_file and (card["folder"] or card["bytes"] > one_file):
                raise TreeError("フォルダは選べません" if card["folder"] else f"大きすぎます（{one_file // 1024**2} MB まで）")
            expected = card["files"] + card["folders"]
            _within_limits(expected, card["bytes"])
            archives._ensure_free_space(box, card["bytes"] + expected * 4096)  # noqa: SLF001
            skipped = Skipped(card["skipped"], card["skipped_count"])
            made: dict[str, tuple[Path, int, int]] = {}
            lost: set[str] = set()                     # 作れなかったフォルダ
            seen = got = 0
            while (member := _next(tar, bounded)) is not None:
                name = archives._safe_member_name(member.name)  # noqa: SLF001
                parent = name.rpartition("/")[0]
                seen, got = seen + 1, got + member.size
                if parent in lost:
                    if member.isdir():
                        lost.add(name)
                    continue
                if (not member.isdir() and (member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE) or member.sparse) or seen > expected or got > card["bytes"]
                        or (parent not in made if parent else name != DATA or seen > 1 or member.isdir() != card["folder"])):
                    raise TreeError("届いた物の形が違います")
                target = box.joinpath(*name.split("/"))
                try:
                    if member.isdir():
                        target.mkdir(mode=0o700)
                        made[name] = (target, member.mode, int(member.mtime))
                    else:
                        archives._copy_bounded(tar.extractfile(member), target, member.size)  # noqa: SLF001
                        _dress(target, member.mode & 0o755 | 0o600, int(member.mtime))
                except OSError as exc:
                    if parent == "" or not isinstance(exc, FileExistsError) and exc.errno not in _UNUSABLE:
                        raise
                    skipped.add(name.partition("/")[2], "大文字と小文字・濁点の違いだけの、同じ名前があります" if isinstance(exc, FileExistsError)
                                else "この機械では使えない名前です")
                    if member.isdir():
                        lost.add(name)
            if seen != expected or got != card["bytes"]:
                raise TreeError("届いた物が途中で切れています")
    except (tarfile.TarError, EOFError, UnicodeError, ValueError) as exc:
        raise TreeError("届いた物が途中で切れているか、形が違います") from exc
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise TreeError("空き容量が無くなりました") from exc
        raise
    for target, mode, mtime in reversed(made.values()):          # 中身を作ると日時が変わるので、フォルダは最後に、中から外へ
        _dress(target, mode & 0o755 | 0o700, mtime)
    return {**card, **skipped.view()}


def _dress(path: Path, mode: int, mtime: int) -> None:
    os.chmod(path, mode)
    os.utime(path, (mtime, mtime))


def _next(tar: tarfile.TarFile, bounded: _Bounded) -> tarfile.TarInfo | None:
    tar.members = []                   # 読み終えた見出しを溜めない
    member = tar.next()
    bounded.left = HEAD_LIMIT + (member.size if member else 0)
    return member


def _read_card(tar: tarfile.TarFile) -> dict[str, Any]:
    member = tar.next()
    if member is None or member.name != CARD or not member.isreg() or member.size > CARD_LIMIT:
        raise TreeError("届いた物の形が違います")
    raw = json.loads(tar.extractfile(member).read())
    if not isinstance(raw, dict):
        raise TreeError("届いた物の形が違います")
    name, counts, left = raw.get("name"), [raw.get(key) for key in ("files", "folders", "bytes")], raw.get("rebuilt")
    if (not isinstance(name, str) or not name or name in (".", "..") or "/" in name or _unsendable(name)
            or any(type(count) is not int or count < 0 for count in counts)):
        raise TreeError("届いた物の形が違います")
    return {"name": name, "folder": raw.get("folder") is True, "files": counts[0], "folders": counts[1], "bytes": counts[2],
            "skipped": raw.get("skipped"), "skipped_count": raw.get("skipped_count"),
            "rebuilt": [row[:255] for row in left[:KEEP_REBUILT] if isinstance(row, str) and not _unsendable(row)] if isinstance(left, list) else []}


def box_in(folder: Path, token: str) -> Path:
    return folder / f"{BOX}{token}"


def clear(path: Path) -> None:
    """写しの途中の物・取り消した物を消す。"""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def receive(stream: Readable, folder: Path, token: str) -> dict[str, Any]:
    """stream の中身を folder へ置く。同じ名前があれば番号を付ける。失敗したら、途中の物は残さない。"""
    from app.maintenance.service import DiskTight, require_room

    try:
        require_room("写し", folder)
    except DiskTight as exc:
        raise TreeError(exc.strerror) from exc
    box = box_in(folder, token)
    clear(box)                         # 前に途中で落ちたときの残り
    box.mkdir(mode=0o700)
    try:
        card = unpack(stream, box)
        return {"path": str(_land(box / DATA, folder, card)), **card}
    finally:
        clear(box)


def _land(made: Path, folder: Path, card: dict[str, Any]) -> Path:
    from app.web_collector.save import names

    for name in names(card["name"], folder=card["folder"]):
        target = folder / name
        if os.path.lexists(target):
            continue
        target = files.resolve(str(target), must_exist=False)    # 書けない名前（起動の設定など）と、広げている間に変わった場所を断る
        files.check_landing(made, target)
        try:
            archives._publish_noreplace(made, target)  # noqa: SLF001
        except FileExistsError:
            continue
        return target
    raise TreeError("同じ名前の物が多すぎます。別のフォルダを選んでください")


# ---- 見る・探す（エージェントの道具 machine_files） ----

def look(path: str, offset: int, limit: int) -> dict[str, Any]:
    """フォルダなら中の一覧（offset 個目から limit 個）、ファイルなら文字（offset バイト目から limit バイトまで。行の途中で切らない）。path が空なら、ふだん開く置き場。"""
    if not path:
        return {"places": [{"label": row["label"], "path": row["path"]} for row in files.presets()]}
    place = files.resolve(path)
    if place.is_dir():
        rows = files.list_dir(str(place))["entries"]
        return {"path": str(place), "total": len(rows), "next": offset + limit if offset + limit < len(rows) else None, "entries": [
            {"name": _printed(row["name"]), "folder": row["is_dir"], "size": row["size"], "changed": int(row["mtime"])} for row in rows[offset:offset + limit]]}
    if not place.is_file():
        raise TreeError("ふつうのファイルではありません")
    with place.open("rb") as opened:
        size = os.fstat(opened.fileno()).st_size
        head = opened.read(8192)
        if b"\0" in head:
            return {"path": str(place), "size": size, "binary": True}
        opened.seek(offset)
        data = opened.read(limit)
    if offset + len(data) < size and (line_end := data.rfind(b"\n")) >= 0:
        data = data[:line_end + 1]
    decoder = codecs.getincrementaldecoder(_encoding(head))("replace")
    text = decoder.decode(data, offset + len(data) >= size)
    after = offset + len(data) - len(decoder.getstate()[0])            # 字の途中で切れた分は、次に渡す
    return {"path": str(place), "size": size, "offset": offset, "text": text, "next": after if data and after < size else None}


def _encoding(head: bytes) -> str:
    """先頭から見分けた文字コード。UTF-8 でなければ、日本語の古い文書に多い Shift_JIS。"""
    for name in ("utf-8", "cp932"):
        with contextlib.suppress(UnicodeDecodeError):
            codecs.getincrementaldecoder(name)().decode(head)
            return name
    return "utf-8"


def find(path: str, text: str, *, limit: int = 50) -> dict[str, Any]:
    """名前か中身に text を含むファイル（大文字と小文字は区別しない）。見せない場所・リンク・部品のフォルダは見ない。時間が来たら、そこまでを返す。"""
    top = files.resolve(path)
    same = files._fold if host.folds_case else str  # noqa: SLF001
    hidden = {same(place) for place in files.denied_inside(top)}
    wanted, until, found, cut = text.casefold(), time.monotonic() + FIND_SECONDS, [], False
    for current, folders, names in os.walk(top, followlinks=False):
        folders[:] = sorted(name for name in folders if name not in FIND_SKIP and same(os.path.join(current, name)) not in hidden)
        for name in sorted(names):
            if len(found) >= limit or time.monotonic() > until:
                cut = True
                break
            place = os.path.join(current, name)
            if same(place) in hidden:
                continue
            lines = _lines_with(place, wanted)
            if lines or wanted in unicodedata.normalize("NFC", name).casefold():
                found.append({"path": _printed(place), "lines": lines})
        if cut:
            break
    return {"path": str(top), "found": found, "cut": cut}


def _lines_with(place: str, wanted: str) -> list[dict[str, Any]]:
    try:
        fd = os.open(place, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as opened:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > FIND_FILE_LIMIT:
                return []
            data = opened.read(FIND_FILE_LIMIT)
    except OSError:
        return []
    if b"\0" in data[:8192]:
        return []
    out = []
    for number, line in enumerate(data.decode(_encoding(data[:8192]), "replace").splitlines(), 1):
        if (at := line.casefold().find(wanted)) >= 0:
            out.append({"line": number, "text": line[max(0, at - 80):at + 160].strip()})
            if len(out) == 3:
                break
    return out
