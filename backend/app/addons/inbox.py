"""受け取り箱: ほかの機械の Add-on が作った成果物（asset）を、この機械に写して持つ（約束は docs/addon-lending.md の「受け取り」）。

- 受け取り: `.part` へ書き、切れたら続きから。大きさと SHA-256 が合ってから本当の名前にする。同じ asset は 1 回だけ取る。
- 置き場: 一時フォルダ / Project Lab のプロジェクト / 頼んだ場所に合わせる（既定）。どれでも、まず一時フォルダで受け、確かめてから移す。
- 一時フォルダ: data の下。設定で外付けを選べる（書き換えの多い物で、本体の SSD を減らさないため。配った仕事の作業場所も、同じ設定に従う）。使う前に毎回書けるかを確かめ、
  駄目なら内蔵へ切り替える。守る資料の物は、外付けにも Project Lab（開発の AI が読む）にも自動では置かない。
- 掃除: 日数と大きさの上限で古い順。消すのは一時フォルダの、ここの記録にある物だけ。

外付けは、抜ける・macOS の許可待ちで読み書きが固まる、のどちらも起きる。触るときは必ず `on_drive` を通す。
記録は 1 件 1 ファイルの JSON（data/addon-inbox/records。0600）。パスは持たず、置き場と名前から組み立てる。
"""
from __future__ import annotations

import asyncio
import contextlib
import errno
import functools
import hashlib
import json
import logging
import mimetypes
import os
import re
import shutil
import stat
import threading
import time
import uuid
import weakref
from collections.abc import Callable, Iterator
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx

from app import external_drive
from app.config import data_dir
from app.external_drive import on_drive
from app.jobs import service as jobs
from app.jsonfile import write_json
from app.platforms import host
from app.project_lab import service as project_lab
from app.security.paths import is_within
from app.web_collector import save

logger = logging.getLogger("control_deck.addon_inbox")

# offset から読む応答（200 か 206）。見出しは X-Content-SHA256・X-File-Name（URL 符号化）・Content-Type・Content-Length
Fetch = Callable[[int], AbstractAsyncContextManager[httpx.Response]]

CHUNK = 1024 * 1024
TRIES = 11                       # 続けて進まなかったら諦める回数。間は 1・2・4…30 秒で、合わせて 3 分ほど待つ
WAIT_MAX_S = 30.0
PROGRESS = 1024 * 1024           # これだけ進めば、回数を数え直す
RESERVE = 1024 ** 3              # 受け取った後も残す空き
WRITE_S, SEAL_S = 30.0, 120.0    # 外付けを待つ秒数（1 回書く・仕上げる）
PART_KEEP_S = 24 * 3600          # 途中で止まった物を、続きのために残す時間
FRESH_S = 3600                   # 受け取ったばかりの物は、大きさの上限では消さない（これから使う）
LIST_MAX = 300
DEFAULTS: dict[str, Any] = {"place": "auto", "project_id": "", "external": "", "keep_days": 14, "max_gb": 20}
_ID = re.compile(r"[0-9a-f]{24}-[0-9a-f]{8}")
_IMAGES = {"image/png", "image/jpeg", "image/webp", "image/gif", "image/avif", "image/bmp"}
_BUSY_STATUS = {408, 425, 429}
_SUFFIXES = {"audio/wav": ".wav", "audio/flac": ".flac", "audio/ogg": ".ogg"}        # Python の表に無い・別の形になる物


class InboxError(RuntimeError):
    """受け取れない・扱えない理由。文はそのまま利用者へ見せられる。"""

    def __init__(self, message: str, code: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class _Retry(Exception):
    """間をあけて、もう一度頼む。"""


class _Broken(Exception):
    """届いた中身が、元と違う。"""


class _Unwritable(Exception):
    """書く側（ディスク）の失敗。"""


# ------------------------------------------------------------ 置き場と外付け
def _root() -> Path:
    return data_dir() / "addon-inbox"


def _temp(drive: str) -> Path:
    """一時フォルダ（drive は外付けの根。空なら内蔵）。"""
    return Path(drive) / "AONEXIS" / "received" if drive else _root() / "files"


def _choose(local_only: bool) -> str:
    """新しい物を書く外付けの根。空なら内蔵。"""
    drive = "" if local_only else settings()["external"]
    if drive:
        try:
            external_drive.probe(drive, _temp(drive))
        except OSError as exc:
            logger.warning("外付けに書けないので、内蔵に置きます: %s", exc.strerror or exc)
            drive = ""
    if not drive:
        _temp("").mkdir(parents=True, exist_ok=True, mode=0o700)
    return drive


def scratch(name: str, *, local_only: bool = False) -> Path | None:
    """作り直せて書き換えの多い物（配った仕事の作業場所など）を置く、選んである外付けのフォルダ。内蔵に置くときは None。"""
    drive = "" if local_only else settings()["external"]
    if not drive:
        return None
    folder = Path(drive) / "AONEXIS" / name
    try:
        external_drive.probe(drive, folder)
    except OSError as exc:
        logger.warning("外付けに書けないので、内蔵に置きます: %s", exc.strerror or exc)
        return None
    return folder


def notice() -> str:
    """選んだ外付けが使えないときの、画面に出す文。使えていれば空。"""
    drive = settings()["external"]
    if not drive:
        return ""
    try:
        external_drive.probe(drive, _temp(drive))
    except OSError:
        return f"外付けが見えないので内蔵に置いています（{Path(drive).name}）"
    return ""


def drives() -> list[dict[str, Any]]:
    """選べる外付け。"""
    rows = []
    for row in host.external_drives():
        try:
            free = on_drive(row["path"], shutil.disk_usage, row["path"]).free
        except OSError:
            free = None
        rows.append({**row, "free": free})
    return rows


# ------------------------------------------------------------ 設定
def settings() -> dict[str, Any]:
    try:
        saved = json.loads((_root() / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    return {name: saved[name] if isinstance(saved, dict) and type(saved.get(name)) is type(value) else value
            for name, value in DEFAULTS.items()}


def save_settings(patch: dict[str, Any]) -> dict[str, Any]:
    before = settings()
    value = {**before, **patch}
    if value["place"] == "project":
        project_lab.resolve_project(value["project_id"])
    else:
        value["project_id"] = ""
    # 抜いてある間も、日数などは変えられる
    if value["external"] not in ("", before["external"]) and value["external"] not in [row["path"] for row in host.external_drives()]:
        raise InboxError("その場所は選べません。つないである外付けから選んでください", "drive_not_allowed", 422)
    _root().mkdir(parents=True, exist_ok=True, mode=0o700)
    write_json(_root() / "settings.json", value)
    return value


# ------------------------------------------------------------ 記録
_lock = threading.Lock()
_claimed: set[str] = set()


def _key(addon_id: str, asset_id: str) -> str:
    return hashlib.sha256(f"{addon_id}\n{asset_id}".encode()).hexdigest()[:24]


def _record_file(item_id: str) -> Path:
    return _root() / "records" / f"{item_id}.json"


def _save(record: dict[str, Any]) -> None:
    folder = _root() / "records"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_json(_record_file(record["id"]), record, indent=None)


def _load(path: Path) -> dict[str, Any] | None:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        sound = record["id"] == path.stem and record["file"] == Path(record["file"]).name and record["created_at"] > 0
        return record if sound else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _records(key: str = "") -> list[dict[str, Any]]:
    """記録の一覧（新しい順）。key があれば、その asset の物だけ。"""
    found = [record for path in (_root() / "records").glob(f"{key}*.json") if (record := _load(path)) is not None]
    return sorted(found, key=lambda record: record["created_at"], reverse=True)


@contextlib.contextmanager
def _claim(item_id: str) -> Iterator[dict[str, Any] | None]:
    """1 件を、ほかの操作（掃除・移す・消す）と重ねずに扱う。渡すのは、今の記録。"""
    with _lock:
        if item_id in _claimed:
            raise InboxError("ほかの操作の途中です。少し待ってからもう一度押してください", "inbox_busy", 409)
        _claimed.add(item_id)
    try:
        yield _load(_record_file(item_id))
    finally:
        with _lock:
            _claimed.discard(item_id)


def _path(record: dict[str, Any]) -> Path:
    if record["place"] == "project":
        return project_lab.project_root() / record["project_id"] / project_lab.OUTPUT_DIRECTORY / record["file"]
    return _temp(record["drive"]) / record["file"]


def _state(record: dict[str, Any]) -> str:
    """物の様子。ok: 受け取ったまま / changed: 書き換わった / gone: 無い / away: 外付けが見えないので分からない。"""
    drive = record["drive"]

    def look() -> str:
        try:
            info = _path(record).lstat()
        except (FileNotFoundError, NotADirectoryError):
            return "gone" if not drive or external_drive.mounted(drive) else "away"
        same = stat.S_ISREG(info.st_mode) and info.st_size == record["size"] and info.st_mtime_ns == record["mtime_ns"]
        return "ok" if same else "changed"

    try:
        return on_drive(drive, look)
    except OSError:
        return "away"


def _discard(record: dict[str, Any]) -> None:
    """記録を消す。一時フォルダの物なら、物も消す（プロジェクトへ移した物は、もうプロジェクトの物なので残す）。"""
    if record["place"] == "temp":
        drive = record["drive"]
        try:
            if drive and not on_drive(drive, external_drive.mounted, drive):
                raise FileNotFoundError(errno.ENOENT, "外付けが見えません", drive)
            on_drive(drive, _path(record).unlink, True, wait=WRITE_S)
        except OSError as exc:
            raise InboxError("外付けが見えないので消せません。つないでから、もう一度押してください" if drive else "消せませんでした",
                             "inbox_not_removed", 409) from exc
    _record_file(record["id"]).unlink(missing_ok=True)


def _public(record: dict[str, Any]) -> dict[str, Any]:
    return {"path": str(_path(record)), "name": record["name"], "size": record["size"], "sha256": record["sha256"],
            "content_type": record["content_type"]}


def find(addon_id: str, asset_id: str) -> dict[str, Any] | None:
    """受け取ってある asset。receive と同じ形に owner_user_ids（頼んだ人たち。見せてよいかは呼ぶ側が確かめる）を足した物。
    無い・外付けが見えないときは None。外付けを見に行くことがあるので、event loop の上では to_thread で呼ぶ。"""
    held = [record for record in _records(_key(addon_id, asset_id)) if record["state"] == "ready" and _state(record) == "ok"]
    return {**_public(held[0]), "owner_user_ids": [record["owner_user_id"] for record in held]} if held else None


def of_job(job_id: str) -> list[dict[str, Any]]:
    """この Job で受け取った物の名前と置き場（頼んだ AI に、次に開く場所を教える）。"""
    return [{"name": record["name"], "path": str(_path(record)), "size": record["size"], "content_type": record["content_type"]}
            for record in _records() if record["job_id"] == job_id and record["state"] == "ready"]


# ------------------------------------------------------------ 受け取り
_receiving: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()


async def receive(*, addon_id: str, asset_id: str, owner_user_id: int | None, job_id: str, local_only: bool, fetch: Fetch, called: str = "") -> dict[str, Any]:
    """asset を受け取り、{"path","name","size","sha256","content_type"} を返す。もう受け取っていれば fetch を呼ばない。
    called は、相手がファイル名を付けていない（id のまま）ときに付ける名前（拡張子は中身の種類から付ける）。

    fetch が httpx の例外を上げる・5xx を返すときは、間をあけて続きから取り直す。それ以外の例外はそのまま上へ通す。
    受け取れなければ InboxError。途中まで届いた物は 1 日残し、次に頼まれたら続きから取る。"""
    key = _key(addon_id, asset_id)
    job = jobs.get(job_id)
    local_only = local_only or bool(job and job.local_only)
    lock = _receiving.setdefault(key, asyncio.Lock())
    async with lock:
        record = await asyncio.to_thread(_ready, key, owner_user_id, local_only)
        if record is None:
            record = await _download({
                "id": f"{key}-{uuid.uuid4().hex[:8]}", "addon_id": addon_id, "asset_id": asset_id, "owner_user_id": owner_user_id, "job_id": job_id,
                "local_only": local_only, "keep": False, "state": "receiving", "created_at": time.time(), "place": "temp", "project_id": "",
                "name": "", "called": called, "size": None, "sha256": "", "content_type": "", "mtime_ns": 0}, key, fetch)
            record = await save._disk(_settle, record, job.project_id if job else None)  # noqa: SLF001
            try:
                await asyncio.to_thread(sweep)
            except OSError:
                logger.warning("受け取り箱を片付けられませんでした", exc_info=True)
        return _public(record)


def _ready(key: str, owner: int | None, local_only: bool) -> dict[str, Any] | None:
    """もう受け取った物。人ごとに持つ（ほかの人が消した・移したで、自分の物が無くならない）。"""
    for record in _records(key):
        if record["state"] != "ready" or record["owner_user_id"] != owner or _state(record) != "ok":
            continue
        if local_only and record["drive"]:          # 前は守る資料でなかった。外付けの写しは残さない
            _discard(record)
            continue
        if local_only and not record["local_only"]:
            record["local_only"] = True
            _save(record)
        return record
    return None


class _Part:
    """受け取りの途中の物。done まで書いてあり、digest はそこまでの SHA-256。読み書きは _io から呼ぶ。"""

    def __init__(self, record: dict[str, Any]) -> None:
        self.record, self.done, self.digest = record, 0, hashlib.sha256()

    def _open(self, flags: int = 0) -> int:
        return os.open(_path(self.record), os.O_RDWR | os.O_NOFOLLOW | flags, 0o600)

    def rewind(self) -> None:
        self.done, self.digest = 0, hashlib.sha256()

    def room(self, size: int) -> None:
        from app.maintenance.service import require_room

        require_room("成果物の受け取り", _path(self.record).parent)     # DiskTight は OSError（ENOSPC）。下の断りと同じ扱いになる
        free = shutil.disk_usage(_path(self.record).parent).free
        if free < size + RESERVE:
            raise OSError(errno.ENOSPC, f"空きが足りません（この成果物は {size / 1024 ** 2:,.0f} MB、空きは {free / 1024 ** 2:,.0f} MB）")

    def create(self) -> None:
        os.close(self._open(os.O_CREAT | os.O_TRUNC))
        self.rewind()

    def write(self, data: bytes) -> None:
        with os.fdopen(self._open(os.O_CREAT), "wb") as stream:         # done から書く（前の失敗で、その先に半端な続きがあることがある）
            stream.seek(self.done)
            stream.write(data)
        self.digest.update(data)
        self.done += len(data)

    def reread(self) -> None:
        with os.fdopen(self._open(), "rb") as stream:
            while data := stream.read(CHUNK):
                self.digest.update(data)
                self.done += len(data)

    def seal(self) -> None:
        """大きさと SHA-256 を確かめ、ディスクへ出し切ってから、本当の名前にする。"""
        descriptor = self._open()
        try:
            os.fsync(descriptor)
            size = os.fstat(descriptor).st_size
        finally:
            os.close(descriptor)
        if size != self.record["size"] or self.digest.hexdigest() != self.record["sha256"]:
            raise _Broken
        path = _path(self.record)
        target = _put(path, path.parent, self.record["name"], self.record["id"])
        self.record.update(state="ready", file=target.name, name=target.name, mtime_ns=target.lstat().st_mtime_ns, created_at=time.time())


async def _io(part: _Part, call: Callable, *args: Any, wait: float = WRITE_S) -> None:
    """途中の物への読み書き。別の thread で行い、取り消されても 1 回分が終わるまで待つ（後から書かれない）。"""
    try:
        await save._disk(functools.partial(on_drive, part.record["drive"], call, *args, wait=wait))  # noqa: SLF001
    except OSError as exc:
        raise _Unwritable(exc.strerror or str(exc)) from exc


def _begin(first: dict[str, Any], local_only: bool) -> _Part:
    item_id = first["id"][:25] + uuid.uuid4().hex[:8]
    return _Part({**first, "id": item_id, "drive": _choose(local_only), "file": f".{item_id}.part"})


def _resume(key: str, first: dict[str, Any]) -> _Part | None:
    """前に途中で止まった物の続き。"""
    for record in _records(key):
        if record["state"] != "receiving" or (first["local_only"] and record["drive"]):
            continue
        part = _Part({**record, **{name: first[name] for name in ("owner_user_id", "job_id", "created_at")},
                      "local_only": record["local_only"] or first["local_only"]})
        try:
            on_drive(record["drive"], part.reread, wait=SEAL_S)
        except OSError:
            continue
        if part.done <= record["size"]:
            _save(part.record)
            return part
    return None


def _head(response: httpx.Response, offset: int) -> tuple[int, dict[str, Any]]:
    """応答の見出しから、(どこからの中身か, 元の大きさ・SHA-256・名前・種類)。"""
    code, headers = response.status_code, response.headers
    if code >= 500 or code in _BUSY_STATUS:
        raise _Retry(f"HTTP {code}")
    if code == 416:                 # 続きが無いと言われた。元が変わったので、頭から
        return -1, {}
    if code not in (200, 206):
        raise InboxError(f"成果物を取り出せません（HTTP {code}）", "asset_unavailable")
    span = re.fullmatch(r"bytes (\d+)-\d+/(\d+)", headers.get("content-range", "")) if code == 206 else None
    length, sha = headers.get("content-length", ""), headers.get("x-content-sha256", "").lower()
    if not (span or length.isdecimal()) or not re.fullmatch(r"[0-9a-f]{64}", sha) or headers.get("content-encoding", "identity") != "identity":
        raise InboxError("成果物の大きさと SHA-256 が分からないため、受け取りません", "asset_unverified")
    start = int(span[1]) if span else offset if code == 206 else 0
    return start, {"size": int(span[2]) if span else start + int(length), "sha256": sha,
                   "name": unquote(headers.get("x-file-name", "")), "content_type": headers.get("content-type", "")}


async def _fill(part: _Part, fetch: Fetch) -> None:
    """1 回分を受けて書く。切れたときも、届いた所までは書いてから例外を上げる。"""
    record = part.record
    async with fetch(part.done) as response:
        start, head = _head(response, part.done)
        new = (record["size"], record["sha256"]) != (head.get("size"), head.get("sha256"))
        if start < 0 or start > 0 and (start != part.done or new):
            part.rewind()
            raise _Retry("続きが元と合わないので、頭から取り直します")
        if start != part.done:
            part.rewind()
        if new:
            await _io(part, part.room, head["size"])
            kind = head["content_type"].partition(";")[0].strip().lower()
            kind = kind if re.fullmatch(r"[\w.+-]+/[\w.+-]+", kind) else "application/octet-stream"
            record.update(head, content_type=kind, name=_file_name(head["name"], record["asset_id"], kind, record.get("called") or ""))
            await asyncio.to_thread(_save, record)
            await _io(part, part.create)
        held, cut = bytearray(), None
        try:
            async for chunk in response.aiter_raw():          # 圧縮は開かない（_head も断る）
                held += chunk
                if part.done + len(held) > record["size"]:
                    raise _Broken
                if len(held) >= CHUNK:
                    await _io(part, part.write, bytes(held))
                    held.clear()
        except httpx.HTTPError as exc:
            cut = exc
        if held:
            await _io(part, part.write, bytes(held))
        if cut is not None:
            raise cut


def _drop(part: _Part) -> None:
    with contextlib.suppress(InboxError):       # 外付けが見えなければ、つないだ後の掃除が消す
        _discard(part.record)


async def _download(first: dict[str, Any], key: str, fetch: Fetch) -> dict[str, Any]:
    part = await asyncio.to_thread(_resume, key, first) or await asyncio.to_thread(_begin, first, first["local_only"])
    tries = broken = 0
    while True:
        before, reason = part.done, ""
        with _claim(part.record["id"]):
            try:
                if part.record["size"] is None or part.done < part.record["size"]:
                    await _fill(part, fetch)
                if part.done == part.record["size"]:
                    await _io(part, part.seal, wait=SEAL_S)
                    await asyncio.to_thread(_save, part.record)
                    return part.record
            except _Unwritable as exc:
                if not part.record["drive"]:
                    await asyncio.to_thread(_drop, part)
                    raise InboxError(f"受け取れません: {exc}", "asset_no_space" if getattr(exc.__cause__, "errno", 0) == errno.ENOSPC else "asset_not_written",
                                     507) from exc
                logger.warning("外付けに書けなくなったので、内蔵で受け取り直します: %s", exc)
                await asyncio.to_thread(_drop, part)
                part, tries = await asyncio.to_thread(_begin, first, True), 0
                continue
            except _Broken:
                broken, reason = broken + 1, "中身が元と違う"
                if broken > 1:
                    await asyncio.to_thread(_drop, part)
                    raise InboxError("受け取った中身が元と違います（大きさか SHA-256 が合いません）", "asset_checksum") from None
                part.rewind()
            except InboxError:
                await asyncio.to_thread(_drop, part)
                raise
            except (httpx.HTTPError, _Retry) as exc:
                reason = str(exc) or type(exc).__name__
        moved = part.done - before
        if not reason and moved >= PROGRESS:
            continue                    # 相手が小分けで返した
        tries = 1 if moved >= PROGRESS else tries + 1
        if tries >= TRIES:
            raise InboxError(f"成果物の受け取りが途中で切れました（{part.done:,} バイトまで届きました）。もう一度頼むと、続きから受け取ります", "asset_interrupted")
        logger.info("成果物の受け取りをやり直します（%d 回目）: %s", tries, reason or "途中で終わった")
        await asyncio.sleep(min(WAIT_MAX_S, 2.0 ** (tries - 1)))


# ------------------------------------------------------------ 名前と置き先
def _nameless(name: str, asset_id: str) -> bool:
    """人が付けた名前でない（空・asset の id のまま・番号だけ）。"""
    stem, own = (re.sub(r"[\s:_.-]", "", text.lower()) for text in (Path(name).stem, asset_id))
    return not name or stem == own or re.fullmatch(r"(?:asset|file|output)?[0-9a-f]{16,}", stem) is not None


def _file_name(raw: str, asset_id: str, kind: str, called: str = "") -> str:
    """相手の言う名前（id のままなら called）を、フォルダを含まない・長すぎない・拡張子のあるファイル名に直す。"""
    from app.knowledge.upload import safe_name

    name, suffix = safe_name(raw), _SUFFIXES.get(kind) or mimetypes.guess_extension(kind) or ""
    if _nameless(name, asset_id) and (better := safe_name(called.replace("/", "／"))):
        # 題名の中の点は、拡張子とは限らない。Python の表は .wav を audio/x-wav と言うので、付ける拡張子そのものとも比べる
        named = mimetypes.guess_type(better)[0] == kind or bool(suffix) and Path(better).suffix.lower() == suffix
        name = better if named else better + (suffix or Path(name).suffix)
    name = name or safe_name(asset_id.replace(":", "-")) or "asset"
    if kind != "application/octet-stream" and not re.search("[A-Za-z]", Path(name).suffix):       # 「第1.5話」の .5 は拡張子でない
        name += suffix
    suffix = Path(name).suffix
    return name[: len(name) - len(suffix)].encode()[:180].decode(errors="ignore") + suffix      # 1 つの名前は 255 バイトまで（日本語は 1 字 3 バイト）


def _put(part: Path, folder: Path, name: str, item_id: str) -> Path:
    """part を folder の name へ動かす。同じ名前があれば番号を付ける（上書きしない）。"""
    try:
        return save._place(part, folder, name, None)  # noqa: SLF001
    except save.SaveError:              # いつも同じ名前を付ける Add-on で、番号も使い切った
        return save._place(part, folder, f"{Path(name).stem}-{item_id[-8:]}{Path(name).suffix}", None)  # noqa: SLF001


def _settle(record: dict[str, Any], asked_from: str | None) -> dict[str, Any]:
    """設定の置き先へ移す。移せなければ一時フォルダのまま（受け取った物は失わない）。asked_from は頼んだ Project Lab の project。"""
    chosen = settings()
    project_id = {"project": chosen["project_id"], "auto": asked_from}.get(chosen["place"])
    if not project_id or record["local_only"]:
        return record
    try:
        return to_project(record["id"], project_id)
    except (InboxError, project_lab.ProjectLabError, OSError) as exc:
        logger.warning("Project Lab へ置けないので、一時フォルダに残します: %s", exc)
        return record


def _copy(record: dict[str, Any], target: Path) -> None:
    source, drive = _path(record), record["drive"]
    if not drive:
        with contextlib.suppress(OSError):      # 同じディスクなら、写さずに済む
            os.link(source, target)
            return

    def read(offset: int) -> bytes:
        with source.open("rb") as stream:
            stream.seek(offset)
            return stream.read(CHUNK)

    digest = hashlib.sha256()
    with target.open("xb") as stream:
        while data := on_drive(drive, read, stream.tell(), wait=WRITE_S):
            stream.write(data)
            digest.update(data)
        os.fchmod(stream.fileno(), 0o600)
        stream.flush()
        os.fsync(stream.fileno())
    if digest.hexdigest() != record["sha256"]:
        raise InboxError("一時フォルダの物が壊れています。もう一度受け取ってください", "asset_checksum", 409)


def to_project(item_id: str, project_id: str) -> dict[str, Any]:
    """一時フォルダの物を、Project Lab のプロジェクトの成果物の場所へ移す。"""
    with _claim(item_id) as record:
        if record is None or record["state"] != "ready" or _state(record) != "ok":
            raise InboxError("受け取った物が見つかりません（外付けの物は、つないでからもう一度押してください）", "inbox_not_found", 404)
        if record["place"] == "project":
            raise InboxError("もう Project Lab にあります", "inbox_moved", 409)
        folder = project_lab.output_directory(project_lab.resolve_project(project_id))
        if record["local_only"] and any(is_within(folder, Path(row["path"])) for row in host.external_drives()):
            raise InboxError("守る資料の成果物は、外付けのディスクにあるプロジェクトへは移せません", "local_only", 409)
        name, suffix = record["name"], Path(record["name"]).suffix
        if not project_lab.is_artifact_name(name) and project_lab.is_artifact_name(f"received{suffix}"):
            name = f"received-{item_id[-8:]}{suffix}"       # 秘密や設定に見える名前は、成果物の一覧に出ない
        part = folder / f".{uuid.uuid4().hex}.part"
        try:
            _copy(record, part)
            target = _put(part, folder, name, item_id)
        finally:
            part.unlink(missing_ok=True)
        moved = {**record, "place": "project", "project_id": project_id, "drive": "", "file": target.name, "name": target.name,
                 "mtime_ns": target.lstat().st_mtime_ns}
        _save(moved)
        try:
            on_drive(record["drive"], _path(record).unlink, True, wait=WRITE_S)
        except OSError:                 # 写した直後に外付けが抜けた。次につないだとき、掃除が消す
            _save({**record, "id": f"{item_id[:25]}{uuid.uuid4().hex[:8]}", "state": "left", "keep": False})
        return moved


# ------------------------------------------------------------ 一覧・残す・消す・掃除
def viewable(kind: str) -> bool:
    """画面の中で開いてよい種類（画像・音・動画）。中でプログラムが動く形（SVG・HTML）は入れない。"""
    return kind in _IMAGES or kind.startswith(("audio/", "video/"))


def get(item_id: str, owner: int | None) -> dict[str, Any]:
    """1 件の記録。owner は見ている人（None なら全員の物）。"""
    record = _load(_record_file(item_id)) if _ID.fullmatch(item_id) else None
    if record is None or record["state"] != "ready" or (owner is not None and record["owner_user_id"] != owner):
        raise InboxError("受け取った物が見つかりません", "inbox_not_found", 404)
    return record


def file_of(record: dict[str, Any]) -> Path:
    state = _state(record)
    if state == "away":
        raise InboxError("外付けが見えないので開けません。つなぐと開けます", "drive_missing", 409)
    if state != "ok":
        raise InboxError("受け取った物が、置いた場所にありません（消した・移した・書き換えた）", "inbox_not_found", 404)
    return _path(record)


def view(record: dict[str, Any], *, available: bool = True, addons: dict[str, str] | None = None) -> dict[str, Any]:
    """画面へ返す 1 件（機械の中の場所は出さない）。addons は拡張機能の id → 画面の名前。"""
    return {**{name: record[name] for name in ("id", "addon_id", "name", "size", "content_type", "created_at", "keep", "local_only", "project_id", "owner_user_id")},
            "addon_name": (addons or {}).get(record["addon_id"]) or record["addon_id"],
            "where": "project" if record["place"] == "project" else "external" if record["drive"] else "internal",
            "viewable": viewable(record["content_type"]), "available": available}


def listing(owner: int | None) -> dict[str, Any]:
    """受け取った物（新しい順）。無くなった物は出さない（記録は掃除が片付ける）。外付けが見えない間の物は、available を偽にして出す。"""
    from app.addons import registry

    addons = {manifest.id: manifest.name for manifest, _warnings in registry.manifests()}
    rows = [view(record, available=state == "ok", addons=addons) for record in _records()
            if record["state"] == "ready" and (owner is None or record["owner_user_id"] == owner) and (state := _state(record)) in ("ok", "away")]
    chosen = settings()
    return {"items": rows[:LIST_MAX], "count": len(rows), "temp_bytes": sum(row["size"] for row in rows if row["where"] != "project"),
            "keep_days": chosen["keep_days"], "max_gb": chosen["max_gb"], "notice": notice()}


def set_keep(item_id: str, keep: bool) -> dict[str, Any]:
    with _claim(item_id) as record:
        if record is None:
            raise InboxError("受け取った物が見つかりません", "inbox_not_found", 404)
        record["keep"] = keep
        _save(record)
        return record


def remove(item_id: str) -> None:
    with _claim(item_id) as record:
        if record is not None:
            _discard(record)


def sweep() -> dict[str, int]:
    """日数と大きさの上限で、一時フォルダの物を古い順に消す。残す印の物・見えない外付けの物は触らない。"""
    chosen, now = settings(), time.time()
    doomed, rest = [], []
    for record in reversed(_records()):
        age = now - record["created_at"]
        if record["state"] != "ready":
            if age > PART_KEEP_S or record["state"] == "left":
                doomed.append(record)
            continue
        state, temp = _state(record), record["place"] == "temp"
        if state == "gone" or state == "changed" and not temp:         # 利用者が消した。プロジェクトの中で書き換えた物は、もう受け取った物ではない
            doomed.append(record)
        elif state != "away" and temp and not record["keep"]:
            (doomed if age > chosen["keep_days"] * 86400 else rest).append(record)
    over = sum(record["size"] for record in rest) - chosen["max_gb"] * 1024 ** 3
    for record in rest:
        if over > 0 and now - record["created_at"] > FRESH_S:
            doomed.append(record)
            over -= record["size"]
    removed = 0
    for record in doomed:
        # 途中で「残す」に変わった・ほかの操作の途中・外付けが抜けた物は、次の回に見直す
        with contextlib.suppress(InboxError), _claim(record["id"]) as current:
            if current == record:
                _discard(current)
                removed += 1
    if removed:
        logger.info("受け取り箱を片付けました: %d 件", removed)
    return {"removed": removed}
