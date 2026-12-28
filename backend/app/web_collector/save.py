"""公開の URL のファイルを 1 つ保存する共通の関数（ファイル画面の「URL から保存」・チャットの save_file・Workflow の http.download・
Knowledge の URL 取り込みが同じ `save_url` を使う。取得先の決まった配布物は download.py）。

順番: 秘密の会話の確認 → リダイレクトの各段で robots.txt の関所と egress の検査 → 401/403/429・ログインや確認の画面は止まる →
名前（Content-Disposition → URL → 種類）→ 種類（拡張子と中身の先頭の両方。実行できる物・HTML・分からない物は断る）→
同じフォルダの隠しファイル（.part）へ書く → 置き換え。同じ名前があれば上書きせず番号を付ける。
途中で切れた・遅すぎる・上限を超えた・取り消したときは何も残さない。ディスクの操作は別スレッドで行い、サーバーを止めない。
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, unquote_to_bytes, urlsplit

import httpx

from app.security.offline import ensure_external_allowed
from app.web_collector import egress, robots

CHUNK = 256 * 1024       # まとめてディスクへ書く大きさ
SLOW_S, SLOW_BYTES = 60, 64 * 1024      # この秒数にこれだけ届かない相手は止める（1 バイトずつ送り続ける相手に、いつまでも付き合わない）
TEXT = frozenset({".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".jsonl", ".xml", ".yaml", ".yml", ".log", ".tex", ".bib", ".srt", ".vtt", ".ics"})
_ZIP_KINDS = (".zip", ".epub", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp")
_ISO_MEDIA = (".mp4", ".m4v", ".mov", ".m4a", ".heic", ".avif")
# 中身の先頭の印（位置, 印, その印を持つ拡張子。先頭が既定）。ここに無い形（実行ファイル・dmg・pkg など）は、名前が何でも保存しない
_SIGNS: tuple[tuple[int, bytes, tuple[str, ...]], ...] = (
    (0, b"PK\x03\x04", _ZIP_KINDS), (0, b"PK\x05\x06", _ZIP_KINDS), (0, b"{\\rtf", (".rtf",)),
    (0, b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", (".doc", ".xls", ".ppt")),
    (0, b"\x89PNG\r\n\x1a\n", (".png",)), (0, b"\xff\xd8\xff", (".jpg", ".jpeg")), (0, b"GIF8", (".gif",)), (8, b"WEBP", (".webp",)),
    (0, b"II*\x00", (".tif", ".tiff")), (0, b"MM\x00*", (".tif", ".tiff")), (4, b"ftyp", _ISO_MEDIA),
    (0, b"ID3", (".mp3",)), (0, b"\xff\xfb", (".mp3",)), (0, b"\xff\xf3", (".mp3",)), (0, b"\xff\xf2", (".mp3",)),
    (0, b"\xff\xf1", (".aac",)), (0, b"\xff\xf9", (".aac",)), (8, b"WAVE", (".wav",)), (0, b"fLaC", (".flac",)),
    (0, b"OggS", (".ogg", ".oga", ".opus", ".ogv")), (0, b"\x1a\x45\xdf\xa3", (".webm", ".mkv")), (8, b"AVI ", (".avi",)),
    (0, b"\x1f\x8b", (".gz", ".tgz")), (0, b"BZh", (".bz2",)), (0, b"\xfd7zXZ\x00", (".xz",)), (0, b"\x28\xb5\x2f\xfd", (".zst",)),
    (0, b"7z\xbc\xaf\x27\x1c", (".7z",)), (0, b"Rar!\x1a\x07", (".rar",)), (257, b"ustar", (".tar",)),
)
KINDS = TEXT | {".pdf"} | {suffix for _, _, suffixes in _SIGNS for suffix in suffixes}
# 中身だけでは 1 つに決まらないときの手がかり（拡張子の無い URL）
_BY_TYPE = {
    "application/epub+zip": ".epub", "application/msword": ".doc", "application/vnd.ms-excel": ".xls", "application/vnd.ms-powerpoint": ".ppt",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.oasis.opendocument.text": ".odt", "application/vnd.oasis.opendocument.spreadsheet": ".ods",
    "application/vnd.oasis.opendocument.presentation": ".odp", "video/quicktime": ".mov", "video/x-matroska": ".mkv", "audio/mp4": ".m4a", "audio/x-m4a": ".m4a", "image/heic": ".heic", "image/avif": ".avif",
    "text/csv": ".csv", "text/tab-separated-values": ".tsv", "application/json": ".json", "text/markdown": ".md",
    "application/xml": ".xml", "text/xml": ".xml", "application/yaml": ".yaml", "text/calendar": ".ics",
}
# 中身の先頭で断る物（Windows・Linux・macOS の実行ファイル・スクリプト）。後ろに PDF の印が隠れていても、ここで先に止める
_PROGRAMS = (b"MZ", b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")
# 名前で断る物（理由をはっきり言うための表。ここに無くても、KINDS に無い物は保存しない）
_RUNS = frozenset((".exe .msi .msix .com .scr .dll .sys .bat .cmd .ps1 .vbs .wsf .hta .lnk .jar .apk .ipa .dmg .pkg .app .deb .rpm .appimage "
                   ".run .sh .bash .zsh .command .workflow .docm .xlsm .pptm").split())
_PAGES = (".php", ".aspx", ".asp", ".jsp", ".cgi", ".do", ".html", ".htm")      # ファイルの種類ではなく、サイトの仕組みの名前
_HEAD = 4096
_BINARY = re.compile(rb"[\x00-\x08\x0e-\x1a\x1c-\x1f]")
_HTML = re.compile(rb"<!doctype\s+html|<html[\s>]", re.I)
_NAME_EXT = re.compile(r"filename\*\s*=\s*([\w.-]+)'[^']*'([^;\s]+)", re.I)
_NAME = re.compile(r'filename\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^;]+))', re.I)
_LEAVE = {401: "ログインが要ります", 403: "サイトが断りました", 429: "サイトが、しばらく待つよう求めています"}
_LOGIN = "ファイルではなく Web ページが返りました（ログイン・ロボット確認・案内の画面の可能性）。保存しません"


class SaveError(Exception):
    """保存しなかった理由。文はそのまま利用者へ見せられる。status は Web 収集の状態の名前（robots_denied・blocked・too_large など）。"""

    def __init__(self, message: str, status: str = "failed"):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Saved:
    path: Path
    size: int
    url: str        # リダイレクトの後の URL
    content_type: str = ""      # 応答の Content-Type（文字コードの申告を含む）


def shown(url: str) -> str:
    """題・監査・記録に残してよい URL（鍵が入ることのある query と認証の部分を除く）。"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "（URL の形が正しくありません）"
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}{parts.path}"[:300]


def _header_name(headers: httpx.Headers) -> str:
    """Content-Disposition のファイル名。filename*（RFC 5987。文字コードつき）を先に、無ければ filename。"""
    raw = next((v for k, v in headers.raw if k.lower() == b"content-disposition"), b"")[:4096]
    try:
        value = raw.decode("utf-8")
    except UnicodeDecodeError:
        value = raw.decode("cp932", errors="replace")       # 古い日本語のサイトは、そのまま Shift_JIS で書く
    if match := _NAME_EXT.search(value):
        try:
            return unquote_to_bytes(match[2].strip('"')).decode(match[1], errors="replace")
        except (LookupError, UnicodeError):       # 知らない・使えない文字コードの名前
            pass
    if match := _NAME.search(value):
        return unquote(re.sub(r"\\(.)", r"\1", match[1]) if match[1] is not None else match[2].strip())
    return ""


def _url_name(url: str) -> str:
    return unquote(urlsplit(url).path.rstrip("/").rpartition("/")[2])


def file_name(headers: httpx.Headers, url: str, head: bytes, kinds: frozenset[str] | set[str] = KINDS) -> str:
    """保存する名前。拡張子は中身と合う物にする（無ければ付ける）。保存しない種類なら SaveError。"""
    from app.knowledge.upload import safe_name

    name = safe_name(_header_name(headers)) or safe_name(_url_name(url))
    if "gzip" in headers.get("content-encoding", "").lower() and not head.startswith(b"\x1f\x8b"):
        name = re.sub(r"(\.t)gz$|\.gz$", lambda m: ".tar" if m[1] else "", name, flags=re.I)       # 通信の途中で展開済み。中身に合わせて名前からも外す
    suffix = Path(name).suffix.lower()
    if suffix in _RUNS:
        raise SaveError(f"実行できるファイル（{suffix}）は保存しません", "unsupported")
    media = headers.get("content-type", "").partition(";")[0].strip().lower()
    text = not _BINARY.search(head) or head[:2] in (b"\xff\xfe", b"\xfe\xff")
    if head.startswith(b"#!") or not text and head.startswith(_PROGRAMS):
        raise SaveError("中身が実行できるファイルなので、保存しません", "unsupported")
    looks_html = head.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] == b"<" and _HTML.search(head)
    if text and not head.startswith(b"%PDF-") and (looks_html or media in ("text/html", "application/xhtml+xml") and suffix not in TEXT):
        raise SaveError(_LOGIN, "unsupported")
    if b"%PDF-" in head[:1024] and not (text and suffix in TEXT):
        real: tuple[str, ...] = (".pdf",)
    elif text and suffix in TEXT:
        real = (suffix,)
    else:
        real = next((s for at, sign, s in _SIGNS if head[at:at + len(sign)] == sign), ())
        if real == _ZIP_KINDS and head[30:58] == b"mimetypeapplication/epub+zip":
            real = (".epub",)
        elif not real and text and suffix not in KINDS and (media.startswith("text/") or _BY_TYPE.get(media) in TEXT):
            real = (_BY_TYPE.get(media, ".txt"),)
    guess = _BY_TYPE.get(media)
    if suffix not in real:
        real_suffix = guess if guess in real else real[0] if real and real != (".doc", ".xls", ".ppt") else ""
        if not real_suffix:
            raise SaveError(f"中身が {suffix} の形式ではありません。保存しません" if suffix in KINDS else "ファイルの種類が分からないため保存しません", "unsupported")
        # 別の種類の拡張子が付いていれば直し、拡張子でない物（番号・.php など）は残して後ろへ付ける
        stem = name[: -len(suffix)] if suffix in KINDS or suffix in _PAGES else name
        name, suffix = f"{stem or 'download'}{real_suffix}", real_suffix
    if suffix not in kinds:
        raise SaveError(f"この種類（{suffix}）は、ここでは保存できません", "unsupported")
    return name[: -len(suffix)].encode()[:180].decode(errors="ignore") + suffix       # 1 つの名前は 255 バイトまで（日本語は 1 字 3 バイト）


def names(name: str, *, folder: bool = False) -> Iterator[str]:
    """同じ名前があるときに、順に試す名前。「名前.pdf」「名前 (2).pdf」…。フォルダの名前は、点の後ろも名前のうち。"""
    stem, suffix = (name, "") if folder else (Path(name).stem, Path(name).suffix)
    if stem.lower().endswith(".tar") and suffix:
        stem, suffix = stem[:-4], stem[-4:] + suffix
    yield name
    numbered = re.fullmatch(r"(.+) \((\d{1,3})\)", stem)          # もう番号の付いた名前は、次の番号へ（「絵 (2) (2)」にしない）
    stem, first = (numbered[1], int(numbered[2]) + 1) if numbered else (stem, 2)
    for number in range(first, first + 998):
        yield f"{stem} ({number}){suffix}"


def _place(part: Path, folder: Path, name: str, approve: Callable[[Path], None] | None) -> Path:
    """.part を、使われていない名前へ動かす。同じ名前があれば（どこを指しているリンクでも）「名前 (2).pdf」のように番号を付ける。"""
    for tried in names(name):
        target = folder / tried
        if os.path.lexists(target):
            continue
        if approve is not None:
            approve(target)
        try:
            os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644))     # 名前を取る（ほかの保存と同じ名前を取り合わない）
        except FileExistsError:
            continue
        try:
            os.replace(part, target)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return target
    raise SaveError("同じ名前のファイルが多すぎます。別のフォルダを選んでください")


async def _disk(call: Callable, *args, undo: Callable | None = None, stop: Callable[[], None] | None = None):
    """ディスクの操作を別スレッドで行う。取り消されても終わるまで待ち、済んだことは undo で戻してから伝える（途中で離れると、片付けた後に物ができる）。
    長くかかる操作は、早く終わらせる合図を stop に渡す。"""
    work, stopped = asyncio.ensure_future(asyncio.to_thread(call, *args)), None
    while not work.done():
        try:
            await asyncio.wait([work])
        except asyncio.CancelledError as exc:
            stopped = exc
            if stop is not None:
                stop()
    if stopped is None:
        return work.result()
    if not work.cancelled() and work.exception() is None and undo is not None:
        await _disk(undo, work.result())
    raise stopped


def _open(part: Path):
    part.parent.mkdir(parents=True, exist_ok=True)
    return part.open("wb")


def _overwrite(part: Path, target: Path) -> Path:
    if target.is_file():
        shutil.copymode(target, part)       # 今までの上書きと同じく、許可の設定は元のまま
    os.replace(part, target)
    return target


async def save_url(url: str, folder: Path, *, max_bytes: int, kinds: frozenset[str] | set[str] = KINDS, timeout: float = 60,
                   policy: egress.Policy | None = None, overwrite: Path | None = None, approve: Callable[[Path], None] | None = None,
                   part_name: str = "", progress: Callable[[int, int], None] | None = None) -> Saved:
    """url のファイルを folder へ 1 つ保存する。保存しない・できないときは SaveError（内部のアドレスは EgressRejected、
    秘密の会話は ExternalResearchBlocked のまま上げる）。

    timeout: 応答が途切れてから止めるまでの秒数（全体の締め切りではない。要るなら呼び出し側で asyncio.timeout）。
    途切れなくても、SLOW_S 秒（timeout の方が長ければ timeout）に SLOW_BYTES 届かなければ止める。
    overwrite: 名前も種類も利用者が決めた保存先（Workflow の http.download）。種類を問わず、そのパスへ上書きする。
    approve: 決まった保存先を呼び出し側の決まりで確かめる（ファイル画面の resolve）。断るなら例外。
    part_name: 書きかけの名前を決めておく（再起動の後に同じ物を消せるように）。 progress(受けた大きさ, 全体。分からなければ 0)。"""
    ensure_external_allowed("ファイルの保存")
    policy = policy or egress.DEFAULT_POLICY
    from app.web_collector.fetch import UA

    current, part, last = url, folder / (part_name or f".{uuid.uuid4().hex}.part"), 0.0
    slow, now = max(SLOW_S, timeout), asyncio.get_running_loop().time
    try:
        async with asyncio.timeout(slow) as clock, egress.guarded_client(timeout=timeout, policy=policy, headers={"User-Agent": UA, "Accept": "*/*", "Accept-Encoding": "identity"}) as client:
            for _hop in range(egress.MAX_REDIRECTS + 1):
                parts = urlsplit(current)
                if parts.scheme not in ("http", "https") or not parts.hostname:
                    raise SaveError("http(s) 以外へのリダイレクトは辿りません" if current != url else "http(s) の URL を指定してください", "security_rejected")
                allowed, reason = await robots.check(current, policy=policy)
                if not allowed:
                    raise SaveError(reason, "robots_denied")
                async with client.stream("GET", current) as response:
                    nxt = egress.redirect_target(current, response)
                    if nxt is not None:
                        current = nxt
                        continue
                    if response.status_code >= 400:
                        why = _LEAVE.get(response.status_code)
                        raise SaveError(f"ダウンロード失敗: HTTP {response.status_code}" + (f"（{why}。回避しません）" if why else ""), "blocked" if why else "http_error")
                    over = SaveError(f"ファイルサイズが上限（{max_bytes // 2**20}MB）を超えました", "too_large")
                    total = int(response.headers.get("content-length") or 0)
                    if total > max_bytes:
                        raise over
                    name, head, size, counted, held = "", b"", 0, 0, bytearray()
                    stream = await _disk(_open, part, undo=lambda opened: opened.close())
                    try:
                        async for chunk in response.aiter_bytes():
                            size += len(chunk)
                            if size - counted >= SLOW_BYTES:
                                counted = size
                                clock.reschedule(now() + slow)
                            if size > max_bytes:
                                raise over
                            if overwrite is None and not name:      # 大きな物を最後まで取る前に、先頭だけで種類を決める
                                head += chunk[: _HEAD - len(head)]
                                if len(head) >= _HEAD:
                                    name = file_name(response.headers, current, head, kinds)
                            held += chunk
                            if len(held) >= CHUNK:
                                await asyncio.to_thread(stream.write, bytes(held))
                                held.clear()
                            if progress is not None and time.monotonic() - last >= 0.5:
                                last = time.monotonic()
                                progress(size, total)
                        await asyncio.to_thread(stream.write, bytes(held))
                    finally:
                        await _disk(stream.close)
                    clock.reschedule(None)      # 受け終わった
                    media = response.headers.get("content-type", "")
                    if overwrite is not None:
                        return Saved(await _disk(_overwrite, part, overwrite), size, current, media)
                    if not size:
                        raise SaveError("ファイルが空です", "empty")
                    name = name or file_name(response.headers, current, head, kinds)
                    return Saved(await _disk(_place, part, folder, name, approve, undo=Path.unlink), size, current, media)
            raise SaveError("リダイレクトが多すぎます", "http_error")
    except httpx.TimeoutException as exc:
        raise SaveError(f"ダウンロード失敗: {timeout:g} 秒間、応答がありません", "timeout") from exc
    except TimeoutError as exc:
        raise SaveError(f"ダウンロード失敗: 相手が遅すぎます（{slow:g} 秒に {SLOW_BYTES // 1024} KB も届きません）", "timeout") from exc
    except httpx.ConnectError as exc:
        raise SaveError(egress.down_reason(current, exc), "http_error") from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise SaveError(f"ダウンロード失敗: {type(exc).__name__}: {exc}"[:300], "http_error") from exc
    except OSError as exc:
        raise SaveError(f"保存できませんでした: {exc.strerror or exc}") from exc
    except ValueError as exc:       # 「http://[」のような形・使えないホスト名
        raise SaveError("URL の形が正しくありません", "security_rejected") from exc
    finally:
        with contextlib.suppress(OSError):
            await _disk(part.unlink, True)      # 置き換えた後は無い。失敗・取り消しでは必ず消す
