"""Knowledge の資料を「アクセスしている端末のファイル」から受ける入口（2026-12-04 利用者「本の投入口などはアクセスしている端末からデータを投入したい」）。

アシスタントの添付（workflows/chat_attachments.py）と同じ考え方: multipart で受け、1 MiB ずつディスクへ流し（メモリに全部載せない）、
上限を超えたら 413、書いたものは失敗で必ず消す。違うのは置き場（data_dir/knowledge/uploads/<id>/<安全化した名前>）と
上限（本を想定して既定 1 GiB・config の knowledge.max_upload_mb で変える）と、中身の確かめ（拡張子 + PDF の頭 / EPUB の zip）。

受け取った 1 件は「アップロード ID」で呼ぶ。各取り込み口（pdf-jobs・規格・テキスト・特許文献）は path の代わりに upload_id を取り、
既存の取り込み（判定シート・intake の経路）へそのまま渡す。取り込みが終わったら（成功・失敗・取り消し）discard() で消す。再起動で中断された取り込みは続きから再開するので、その間は消さない（knowledge/ingest_resume.py）。
サーバーのパスで入れる道（path）は残す（エキスパートの表示）。
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import time
import unicodedata
import uuid
import zipfile
from pathlib import Path
from collections.abc import Callable

logger = logging.getLogger("control_deck.knowledge")

CHUNK = 1024 * 1024
TEXT_MAX_BYTES = 5 * 1024 * 1024          # files.service.read_text と同じ（テキストは 5 MB まで）
URL_DEADLINE_S = 600                      # 公開の URL から原本を取る全体の締め切り（少しずつ届く相手に、取り込みを占められない）
STALE_SECONDS = 24 * 3600                 # 取り込まれずに残った一時ファイルを消すまで
SUFFIX_KIND = {".pdf": "pdf", ".epub": "epub", ".md": "text", ".markdown": "text", ".txt": "text"}
_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_META = ".meta.json"


class UploadError(Exception):
    """利用者へ見せる理由つきの失敗。status は HTTP の状態。"""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def max_bytes() -> int:
    from app.config import get_config

    return max(1, int(get_config().knowledge.max_upload_mb)) * 1024 * 1024


def root() -> Path:
    from app.config import data_dir

    return data_dir() / "knowledge" / "uploads"


def safe_name(raw: str) -> str:
    """ファイル名だけを残す（ディレクトリ・制御文字・先頭の点・長さを落とす）。日本語はそのまま。"""
    name = unicodedata.normalize("NFC", (raw or "").replace("\\", "/").split("/")[-1])
    name = "".join(c for c in name if c.isprintable() and c not in '<>:"|?*').strip(" .")
    stem, dot, ext = name.rpartition(".")
    if dot and stem:
        name = stem[:100].rstrip(" .") + "." + ext[:10]
    else:
        name = name[:110]
    return name


def _dir(upload_id: str) -> Path:
    if not _ID_RE.fullmatch(upload_id or ""):
        raise UploadError("アップロードが見つかりません（もう一度ファイルを選んでください）", 404)
    return root() / upload_id


def sweep() -> int:
    """取り込まれずに残った古い一時ファイルを消す（消せなくても続ける）。"""
    base = root()
    if not base.is_dir():
        return 0
    cutoff = time.time() - STALE_SECONDS
    removed = 0
    try:
        from app.knowledge.ingest_resume import referenced_upload_ids

        keep = referenced_upload_ids()      # 再起動のあと続きから取り込む Job がまだ使うもの（終わるまで消さない）
    except Exception:  # noqa: BLE001 - 判定できないときは消さない
        logger.warning("再開の記録を読めないため、一時ファイルの掃除を見送ります", exc_info=True)
        return 0
    for d in base.iterdir():
        try:
            if d.name not in keep and d.is_dir() and d.stat().st_mtime < cutoff:
                shutil.rmtree(d)
                removed += 1
        except OSError:
            logger.warning("アップロードの一時ファイルを消せませんでした: %s", d.name, exc_info=True)
    return removed


def _check_content(path: Path, kind: str) -> None:
    """拡張子だけを信じず、中身も確かめる。"""
    if kind == "pdf":
        with path.open("rb") as fh:
            if b"%PDF-" not in fh.read(1024):
                raise UploadError("PDF ではないようです（ファイルの中身が PDF の形式ではありません）")
    elif kind == "epub":
        try:
            with zipfile.ZipFile(path) as z:
                names = set(z.namelist())
                if "META-INF/container.xml" not in names:
                    raise UploadError("EPUB ではないようです（目次の定義がありません）")
        except zipfile.BadZipFile as exc:
            raise UploadError("EPUB ではないようです（zip として読めません）") from exc
    else:
        if path.stat().st_size > TEXT_MAX_BYTES:
            raise UploadError(f"テキストは {TEXT_MAX_BYTES // 2**20} MiB までです", 413)
        with path.open("rb") as fh:
            if b"\x00" in fh.read(8192):
                raise UploadError("テキストではないようです（バイナリが含まれています）")


def _keep(folder: Path, user_id: int, name: str, kind: str, *, url_origin=None) -> None:
    meta = {"user_id": user_id, "name": name, "kind": kind}
    if url_origin is not None:
        meta["url_origin"] = url_origin
    (folder / _META).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


async def save_url(url: str, user_id: int, *, check_origin: Callable[[str], None] | None = None, seal_origin=None) -> dict:
    """公開の URL の PDF の原本を、同じ置き場へ取る。戻り値は save と同じ形。
    取得は Web 収集の共通の保存（robots.txt の関所・各段の検査・上限）。止まった理由は save.SaveError のまま上げる。"""
    import asyncio

    from app.web_collector import save as web_save

    upload_id = uuid.uuid4().hex
    folder = _dir(upload_id)
    await asyncio.to_thread(sweep)
    try:
        try:
            async with asyncio.timeout(URL_DEADLINE_S):
                saved = await web_save.save_url(url, folder, max_bytes=max_bytes(), kinds={".pdf"})
        except TimeoutError as exc:
            raise web_save.SaveError(f"PDF の取得が {URL_DEADLINE_S / 60:g} 分で終わらないため、やめました。端末へ保存してから、ファイルとして入れてください", "timeout") from exc
        name = saved.path.name
        if check_origin is not None:
            # Final redirect identity remains transient; rejection clears the
            # upload. No URL-derived filename in the durable upload metadata.
            await asyncio.to_thread(check_origin, saved.url)
            safe = folder / "document.pdf"
            saved.path.replace(safe)
            name = safe.name
        envelope = await asyncio.to_thread(seal_origin, upload_id, folder / name) if seal_origin is not None else None
        _keep(folder, user_id, name, "pdf", url_origin=envelope)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return {"upload_id": upload_id, "name": name, "bytes": saved.size, "kind": "pdf", **({"url_origin": envelope} if envelope is not None else {})}


async def save(file, filename: str, user_id: int) -> dict:
    """UploadFile を 1 MiB ずつ流して保存し、検査する。戻り値 {upload_id, name, bytes, kind}。"""
    import asyncio

    name = safe_name(filename)
    kind = SUFFIX_KIND.get(Path(name).suffix.lower())
    if not name or kind is None:
        raise UploadError("PDF・EPUB・テキスト（.md・.txt）のファイルを選んでください")
    limit = max_bytes()
    upload_id = uuid.uuid4().hex
    folder = _dir(upload_id)
    await asyncio.to_thread(sweep)
    await asyncio.to_thread(folder.mkdir, parents=True)
    target = folder / name
    size = 0
    try:
        with target.open("wb") as out:
            while chunk := await file.read(CHUNK):
                size += len(chunk)
                if size > limit:
                    raise UploadError(f"ファイルが大きすぎます（{limit // 2**20} MiB まで）", 413)
                await asyncio.to_thread(out.write, chunk)
        if size == 0:
            raise UploadError("ファイルが空です")
        await asyncio.to_thread(_check_content, target, kind)
        _keep(folder, user_id, name, kind)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return {"upload_id": upload_id, "name": name, "bytes": size, "kind": kind}


def resolve(upload_id: str, user_id: int, *, kinds: tuple[str, ...], url_origin=None) -> Path:
    """アップロード ID から保存したファイルのパスを返す。ほかの利用者のもの・種類違いは断る。"""
    folder = _dir(upload_id)
    try:
        meta = json.loads((folder / _META).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise UploadError("アップロードが見つかりません（もう一度ファイルを選んでください）", 404) from exc
    if meta.get("user_id") != user_id:
        raise UploadError("アップロードが見つかりません（もう一度ファイルを選んでください）", 404)
    if meta.get("kind") not in kinds:
        raise UploadError("この取り込みには使えない種類のファイルです")
    if ("url_origin" in meta and url_origin is None) or meta.get("url_origin") != url_origin:
        raise UploadError("URL の取り込み元を確認できません")
    path = folder / meta["name"]
    if not path.is_file():
        raise UploadError("アップロードが見つかりません（もう一度ファイルを選んでください）", 404)
    if url_origin is not None:
        from app.knowledge.url_origin import file_digest
        if path.name != "document.pdf" or file_digest(path) != url_origin["sha256"]:
            raise UploadError("URL の原本が変わりました")
    return path


def read_text(upload_id: str, user_id: int) -> tuple[str, str]:
    """テキストのアップロードを (本文, ファイル名) で返す（files.service.read_text と同じ読み方）。"""
    path = resolve(upload_id, user_id, kinds=("text",))
    return path.read_text(encoding="utf-8", errors="replace"), path.name


def discard(upload_id: str) -> None:
    """取り込みが終わった（成功・失敗・取り消し）一時ファイルを消す。再開できる間（停止・再起動の中断）は呼ばない。"""
    if _ID_RE.fullmatch(upload_id or ""):
        shutil.rmtree(root() / upload_id, ignore_errors=True)
