"""資料の全文を日本語に訳すサーバー側のキュー（2026-12-04 利用者「図書や規格の英語文は原文を残しておくが、訳文の生成もしてほしい。
時間がかかるなら、サーバー側へキューを出したい。複数キューを入れても処理できるし、中断や再開、停止や、再翻訳や、LLM 利用時の一時待避機能なども」）。

再発明しないための寄せ方（AGENTS.md「再発明しない」）:
- 訳し方・塊の分け方・覚え方・手元の LLM の宛先・利用条件の判定は **doc_translate.py の 1 本**（塊の指紋→訳を meta.translations_ja へ。原文は触らない）。
  このモジュールは「順番に・止まっても続きから・対話に道を譲って」回す係だけ。
- 「いま対話が LLM を使っているか」は models_mgmt/live_stats（ゲートウェイ・内部プロバイダの全要求が通る数え）を読むだけ。自分の要求は差し引く。
- 再起動の後の再開は jobs/service.py の考え方（実行中だった物は自動で続きから）と同じ。ただし jobs の Job は「優先度が作成時に固定・並べ替え不可・
  停止→再開で別の Job になる」ため、1 資料＝1 件の台帳（キュー）として持てない。台帳は data/knowledge/translate-queue.json（jsonfile.write_json の原子書き込み）。
- 済んだ塊は meta.translations_ja に 1 塊ずつ保存済みなので、再開・再起動の続きは「まだ覚えていない塊」を数え直すだけ（台帳には todo を持つが、真実は meta）。

状態: queued（待ち）/ running（実行中）/ paused（一時停止）/ yielded（一時待避）/ stopped（停止）/ done（完了）/ failed（失敗）。
- 一時待避（yielded）: 対話（チャット・アシスタント・Deep Research など同じ LLM を使う要求）が走っていたら、いまの塊を終えたところで譲り、
  対話が終わって idle_seconds（既定 60）空いたら自動で running へ戻る。理由は wait_reason に出す。
- 情報の守り: 判定シート（policy_sheet.read）の決定に従う。AI に入力できない資料（購入した規格など）は入れる前に日本語の理由で断り、実行の直前にも見直す。
  行き先は手元の LLM だけ（doc_translate の宛先は require_local_target を通る）。クラウドへ出す経路はこのモジュールに無い。
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from typing import Any

from app.knowledge import documents, doc_translate, store

logger = logging.getLogger("control_deck.knowledge.translate_queue")

STATES = ("queued", "running", "paused", "yielded", "stopped", "done", "failed")
LABELS = {"queued": "待ち", "running": "実行中", "paused": "一時停止", "yielded": "一時待避", "stopped": "停止", "done": "完了", "failed": "失敗"}
ACTIVE = ("queued", "running", "paused", "yielded")
DEFAULT_SETTINGS = {"yield_enabled": True, "idle_seconds": 60, "default_model": ""}
POLL_SECONDS = 1.0                 # 待避中・待ち行列を見る間隔（試験で短くする）
DEFAULT_SEC_PER_CHUNK = 30.0       # まだ 1 塊も訳していない物の見込み
MAX_ITEMS = 500

_lock = threading.RLock()
_cache: tuple[str, dict] | None = None          # (台帳のパス, 中身)。パスが変われば読み直す（試験ごとに data_dir が違う）
_inflight: dict[str, asyncio.Task] = {}         # 実行中の塊の訳（中断・停止で取り消す）
_own_inflight = 0                               # 自分の LLM 要求の数（対話の数から差し引く）
_last_other_at: float | None = None             # 自分以外が LLM を使っているのを最後に見た時刻（monotonic）
_clock = time.monotonic


class QueueError(RuntimeError):
    """操作を断る理由（利用者に見せてよい日本語）。status は HTTP の状態。"""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------- 台帳（JSON ファイル）

def _path():
    from app.config import data_dir

    root = data_dir() / "knowledge"
    root.mkdir(parents=True, exist_ok=True)
    return root / "translate-queue.json"


def _load() -> dict:
    global _cache
    path = _path()
    with _lock:
        if _cache is not None and _cache[0] == str(path):
            return _cache[1]
        import json

        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        data.setdefault("items", [])
        data["settings"] = {**DEFAULT_SETTINGS, **(data.get("settings") or {})}
        data.setdefault("seq", max([int(i.get("seq", 0)) for i in data["items"]] + [0]))
        _cache = (str(path), data)
        return data


def _save() -> None:
    from app.jsonfile import write_json

    with _lock:
        data = _load()
        write_json(_path(), data, indent=None)


def _reset_memory() -> None:
    """メモリの写しを捨てる（試験で「再起動」を模す。台帳のファイルは残る）。"""
    global _cache, _last_other_at, _own_inflight
    with _lock:
        _cache = None
        _last_other_at = None
        _own_inflight = 0
        _inflight.clear()


def _find(item_id: str) -> dict:
    for item in _load()["items"]:
        if item["id"] == item_id:
            return item
    raise QueueError("そのキューの項目はありません", 404)


def _touch(item: dict, **changes: Any) -> None:
    item.update(changes)
    item["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    _save()


def _view(item: dict) -> dict:
    n = int(item.get("n") or 0)
    todo = len(item.get("todo") or [])
    done = max(0, n - todo)
    spc = float(item.get("sec_per_chunk") or 0) or DEFAULT_SEC_PER_CHUNK
    out = {k: v for k, v in item.items() if k not in ("todo",)}
    out.update({"state_label": LABELS.get(item["state"], item["state"]), "chunks_total": n, "chunks_done": done, "chunks_todo": todo,
                "eta_seconds": None if item["state"] in ("done", "stopped") else int(round(todo * spc))})
    return out


# ---------------------------------------------------------------- 情報の守り

def refuse_reason(doc: dict) -> str | None:
    """キューに入れてはいけない理由（日本語）。入れてよければ None。判定シートを読むだけ（資料の扱いはここで決めない）。"""
    try:
        doc_translate.allowed(doc)          # 判定シートの決定を読むだけ（ここでは判定しない）
    except doc_translate.DocTranslateError:
        return ("この資料（購入した規格など）は利用条件により AI に入力できないため、翻訳のキューには入れられません。"
                "原文はそのまま読めます（判定シートの決定）。")
    return None


# ---------------------------------------------------------------- 操作（同期。ファイルを触るので呼び出し側は to_thread で）

def get_settings() -> dict:
    return dict(_load()["settings"])


def set_settings(patch: dict) -> dict:
    with _lock:
        cur = _load()["settings"]
        if "yield_enabled" in patch:
            cur["yield_enabled"] = bool(patch["yield_enabled"])
        if "idle_seconds" in patch:
            try:
                cur["idle_seconds"] = max(0, min(3600, int(patch["idle_seconds"])))
            except (TypeError, ValueError) as exc:
                raise QueueError("空き時間は 0〜3600 秒の整数で指定してください", 422) from exc
        if "default_model" in patch:
            cur["default_model"] = str(patch["default_model"] or "")[:200]
        _save()
        return dict(cur)


def _next_seq() -> int:
    data = _load()
    data["seq"] = int(data.get("seq", 0)) + 1
    return data["seq"]


def enqueue_sync(ref: str, doc: dict, text: str, start: int, end: int | None, model: str, priority: int, user_id: int | None) -> dict:
    reason = refuse_reason(doc)
    if reason:
        raise QueueError(reason, 422)
    try:
        start, end, chunks = doc_translate.plan_range(text, start, end)
    except doc_translate.DocTranslateError as exc:
        raise QueueError(str(exc), exc.status) from exc
    if not doc_translate.is_english(text[start:end][:3000]):
        raise QueueError("この範囲は英語の文ではないので訳しません", 422)
    with _lock:
        data = _load()
        for it in data["items"]:
            if it["ref"] == ref and it["start"] == start and it["end"] == end and it["state"] in ACTIVE:
                raise QueueError("この資料の同じ範囲はすでにキューにあります", 409)
        if len(data["items"]) >= MAX_ITEMS:
            data["items"] = [i for i in data["items"] if i["state"] in ACTIVE][-MAX_ITEMS // 2:]
        todo = _todo(doc, chunks)
        item = {"id": uuid.uuid4().hex[:10], "ref": ref, "title": str(doc.get("title") or ref)[:200], "start": start, "end": end,
                "src_sha": doc_translate.chunk_key(text[start:end]), "n": len(chunks), "todo": todo, "state": "queued" if todo else "done",
                "priority": max(-10, min(10, int(priority))), "seq": _next_seq(), "model": str(model or "")[:200], "redo": False,
                "user_id": user_id, "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "started_at": "", "finished_at": "",
                "updated_at": "", "sec_per_chunk": 0.0, "error": "", "wait_reason": "", "note": "" if todo else "すべて訳済みでした",
                "last_model": ""}
        data["items"].append(item)
        _touch(item)
        return _view(item)


def _todo(doc: dict, chunks: list[str]) -> list[int]:
    """まだ訳していない英語の塊の番号（1 始まり）。日本語・記号だけの塊は訳さない。"""
    return [i for i, src in enumerate(chunks, 1) if doc_translate.is_english(src) and doc_translate.cached(doc, src) is None]


def list_items() -> list[dict]:
    with _lock:
        items = list(_load()["items"])
    active = sorted((i for i in items if i["state"] in ACTIVE), key=lambda i: (-int(i["priority"]), int(i["seq"])))
    rest = sorted((i for i in items if i["state"] not in ACTIVE), key=lambda i: i.get("updated_at") or "", reverse=True)
    return [_view(i) for i in active + rest]


def _cancel_inflight(item_id: str) -> None:
    task = _inflight.get(item_id)
    if task is not None and not task.done():
        task.get_loop().call_soon_threadsafe(task.cancel)


def pause(item_id: str) -> dict:
    with _lock:
        item = _find(item_id)
        if item["state"] not in ("queued", "running", "yielded"):
            raise QueueError(f"「{LABELS[item['state']]}」の項目は一時停止できません")
        _touch(item, state="paused", wait_reason="")
        _cancel_inflight(item_id)
        return _view(item)


def resume(item_id: str) -> dict:
    with _lock:
        item = _find(item_id)
        if item["state"] not in ("paused", "stopped", "failed"):
            raise QueueError(f"「{LABELS[item['state']]}」の項目は再開できません")
        _touch(item, state="queued", error="", wait_reason="", finished_at="")
        return _view(item)


def stop(item_id: str) -> dict:
    """取り消し。済んだ訳は meta に残る（消さない）。"""
    with _lock:
        item = _find(item_id)
        if item["state"] not in ACTIVE:
            raise QueueError(f"「{LABELS[item['state']]}」の項目は停止できません")
        _touch(item, state="stopped", wait_reason="", finished_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
        _cancel_inflight(item_id)
        return _view(item)


def remove(item_id: str) -> None:
    """一覧から外す（訳は消さない）。動いていない項目だけ。"""
    with _lock:
        item = _find(item_id)
        if item["state"] in ("running", "yielded"):
            raise QueueError("動いている項目は先に停止してください")
        data = _load()
        data["items"] = [i for i in data["items"] if i["id"] != item_id]
        _save()


def set_priority(item_id: str, priority: int) -> dict:
    with _lock:
        item = _find(item_id)
        _touch(item, priority=max(-10, min(10, int(priority))))
        return _view(item)


def move(item_id: str, direction: str) -> dict:
    """待ちの並びの中で 1 つ上・下・先頭へ（同じ優先度の中の順番 seq を入れ替える）。"""
    if direction not in ("up", "down", "top"):
        raise QueueError("方向は up / down / top です", 422)
    with _lock:
        item = _find(item_id)
        group = sorted((i for i in _load()["items"] if i["state"] in ACTIVE and i["priority"] == item["priority"]), key=lambda i: i["seq"])
        k = group.index(item) if item in group else -1
        if k < 0:
            raise QueueError("この項目は並べ替えできません")
        if direction == "top" and k > 0:
            item["seq"] = group[0]["seq"] - 1
        elif direction == "up" and k > 0:
            other = group[k - 1]
            item["seq"], other["seq"] = other["seq"], item["seq"]
        elif direction == "down" and k < len(group) - 1:
            other = group[k + 1]
            item["seq"], other["seq"] = other["seq"], item["seq"]
        _touch(item)
        return _view(item)


def retranslate(item_id: str, chunks: list[int] | None, model: str | None, doc: dict, text: str) -> dict:
    """訳し直す。chunks が空・None なら全部、あれば指定した塊だけ（1 始まり）。model を渡せばモデルを変える。
    前の訳は meta の prev に 1 世代残る（doc_translate.save_chunk）。実行中の項目は先に一時停止か停止してもらう。"""
    reason = refuse_reason(doc)
    if reason:
        raise QueueError(reason, 422)
    with _lock:
        item = _find(item_id)
        if item["state"] in ("running", "yielded", "queued"):
            raise QueueError("動いている・待っている項目は、先に一時停止か停止してから訳し直してください")
        _, _, plan = doc_translate.plan_range(text, item["start"], item["end"])
        if doc_translate.chunk_key(text[item["start"]:item["end"]]) != item["src_sha"] or len(plan) != item["n"]:
            raise QueueError("原文が変わっているので、新しくキューへ入れ直してください", 409)
        english = [i for i, src in enumerate(plan, 1) if doc_translate.is_english(src)]
        if chunks:
            bad = [c for c in chunks if c not in english]
            if bad:
                raise QueueError(f"訳せない塊の番号があります: {bad[:5]}", 422)
            todo = sorted(set(chunks))
        else:
            todo = english
        if not todo:
            raise QueueError("訳し直す塊がありません", 422)
        changes: dict[str, Any] = {"todo": todo, "redo": True, "state": "queued", "error": "", "wait_reason": "", "finished_at": "",
                                   "note": f"訳し直し（{'全部' if not chunks else f'{len(todo)} 塊'}）", "seq": _next_seq()}
        if model is not None:
            changes["model"] = str(model)[:200]
        _touch(item, **changes)
        return _view(item)


# ---------------------------------------------------------------- 対話への道譲り

def _others_active() -> int:
    """自分以外の手元の LLM の要求の数（対話・調査・ほかの機能）。"""
    from app.models_mgmt import live_stats

    return max(0, live_stats.local_active() - _own_inflight)


_probe = _others_active     # 試験で差し替える


def _sample() -> None:
    global _last_other_at
    if _probe() > 0:
        _last_other_at = _clock()


def quiet_for() -> float | None:
    """自分以外が LLM を使わなくなってからの秒数（いま使っていれば 0・まだ見ていなければ None）。"""
    _sample()
    if _last_other_at is None:
        return None
    return max(0.0, _clock() - _last_other_at) if _probe() == 0 else 0.0


def status() -> dict:
    from app.models_mgmt import llm_tasks

    q = quiet_for()
    return {"others_active": _probe(), "quiet_seconds": None if q is None else round(q, 1), "settings": get_settings(), "task_on": llm_tasks.auto_allowed(llm_tasks.TRANSLATE)}


async def _wait_for_idle(item_id: str) -> bool:
    """対話が LLM を使っている間は待避（yielded）し、idle_seconds 空いたら running に戻る。取り消されたら False。"""
    while True:
        with _lock:
            item = _find(item_id)
            if item["state"] not in ("running", "yielded"):
                return False
            settings = _load()["settings"]
            if not settings["yield_enabled"]:
                return True
            need = float(settings["idle_seconds"])
            q = quiet_for()
            if q is None or q >= need:
                if item["state"] == "yielded":
                    _touch(item, state="running", wait_reason="")
                return True
            reason = ("対話（チャット・アシスタント・調査など）が LLM を使っているため待避中です"
                      if q == 0 else f"対話が終わって {int(q)} 秒（{int(need)} 秒空くと自動で戻ります）")
            if item["state"] != "yielded" or item["wait_reason"] != reason:
                _touch(item, state="yielded", wait_reason=reason)
        await asyncio.sleep(POLL_SECONDS)


class _Request:
    """GPU の順番待ちの間に、項目が止められたら切断とみなす代わりの request。"""

    def __init__(self, item_id: str) -> None:
        self._id = item_id

    async def is_disconnected(self) -> bool:
        try:
            return _find(self._id)["state"] not in ("running", "yielded")
        except QueueError:
            return True


# ---------------------------------------------------------------- 実行

def recover_on_start() -> int:
    """起動のとき: 実行中・待避中だった物は待ちへ戻し、自動で続きから回す（一時停止・停止は戻さない）。"""
    n = 0
    with _lock:
        for item in _load()["items"]:
            if item["state"] in ("running", "yielded"):
                _touch(item, state="queued", wait_reason="", note="再起動のあと続きから再開します")
                n += 1
    if n:
        logger.info("翻訳キュー: 再起動で中断された %d 件を続きから再開します", n)
    return n


def _pick() -> dict | None:
    with _lock:
        waiting = [i for i in _load()["items"] if i["state"] == "queued"]
        if not waiting:
            return None
        return min(waiting, key=lambda i: (-int(i["priority"]), int(i["seq"])))


async def _fail(item_id: str, message: str) -> None:
    with _lock:
        try:
            item = _find(item_id)
        except QueueError:
            return
        if item["state"] in ("running", "yielded"):
            _touch(item, state="failed", error=message[:300], wait_reason="", finished_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    logger.warning("翻訳キュー: %s が失敗しました: %s", item_id, message[:200])


async def run_item(item_id: str) -> None:
    """1 件を、止められるか終わるまで回す。1 塊ごとに保存して todo を減らす（止まっても済んだ塊は残る）。"""
    global _own_inflight
    with _lock:
        item = _find(item_id)
        if item["state"] != "queued":
            return
        _touch(item, state="running", error="", wait_reason="", started_at=item.get("started_at") or time.strftime("%Y-%m-%dT%H:%M:%S%z"))
        ref, start, end, model, redo = item["ref"], item["start"], item["end"], item["model"], bool(item.get("redo"))
        sha, n = item["src_sha"], item["n"]
        model = model or _load()["settings"].get("default_model", "")
    try:
        doc = await asyncio.to_thread(documents.get_document, ref)
        reason = refuse_reason(doc)
        if reason:
            await _fail(item_id, reason)
            return
        text = await asyncio.to_thread(documents.document_text, ref)
        _, _, chunks = doc_translate.plan_range(text, start, end)
        if doc_translate.chunk_key(text[start:end]) != sha or len(chunks) != n:
            await _fail(item_id, "原文が変わったため続けられません。新しくキューへ入れ直してください")
            return
        target = await doc_translate.target_for(model)
    except (doc_translate.DocTranslateError, store.KnowledgeError) as exc:
        await _fail(item_id, str(exc))
        return
    request = _Request(item_id)
    while True:
        with _lock:
            item = _find(item_id)
            if item["state"] not in ("running", "yielded"):
                return
            if not item["todo"]:
                _touch(item, state="done", wait_reason="", redo=False, finished_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"), last_model=target.model)
                return
            i = item["todo"][0]
        if not await _wait_for_idle(item_id):
            return
        src = chunks[i - 1]
        if not redo and doc_translate.cached(await asyncio.to_thread(documents.get_document, ref), src):
            ja = None                      # 別の経路ですでに訳された塊は飛ばす
        else:
            began = time.monotonic()
            task = asyncio.ensure_future(doc_translate.translate_chunk(target, src, request))
            _inflight[item_id] = task
            _own_inflight += 1
            try:
                ja = await task
            except asyncio.CancelledError:
                with _lock:
                    stopped_by_user = _find(item_id)["state"] not in ("running", "yielded")
                if stopped_by_user:
                    return                 # 一時停止・停止による取り消し（この塊は捨てる。済んだ塊は残る）
                raise                      # サーバーの終了: 状態は running のまま残り、次の起動で続きから
            except (doc_translate.DocTranslateError, OSError) as exc:
                await _fail(item_id, str(exc) or type(exc).__name__)
                return
            except Exception as exc:  # noqa: BLE001 - 1 件の失敗で台帳の係を落とさない
                await _fail(item_id, f"{type(exc).__name__}: {str(exc)[:200]}")
                return
            finally:
                _own_inflight = max(0, _own_inflight - 1)
                _inflight.pop(item_id, None)
            elapsed = time.monotonic() - began
        if ja is not None:
            await asyncio.to_thread(doc_translate.save_chunk, ref, src, ja, target.model, redo=redo)
        with _lock:
            item = _find(item_id)
            if item["state"] not in ("running", "yielded"):
                return                     # 保存の間に止められた（保存した塊は残す）
            if i in item["todo"]:
                item["todo"].remove(i)
            if ja is not None:
                prev = float(item.get("sec_per_chunk") or 0)
                item["sec_per_chunk"] = round(elapsed if prev <= 0 else prev * 0.7 + elapsed * 0.3, 2)
            _touch(item, last_model=target.model)


async def process_next() -> bool:
    from app.models_mgmt import llm_tasks

    item = _pick()
    if item is None or not llm_tasks.auto_allowed(llm_tasks.TRANSLATE):      # 止めている間は、待ちのまま残る
        return False
    await run_item(item["id"])
    return True


async def queue_loop() -> None:
    """lifespan から 1 本だけ起こす常駐の係。待ちがあれば 1 件ずつ回す（同時に 1 件）。"""
    import os

    if os.environ.get("CONTROL_DECK_TRANSLATE_LOOP", "1") == "0":
        return                     # 試験が台帳を直接回すとき、常駐の係と取り合わないため
    try:
        await asyncio.to_thread(recover_on_start)
    except Exception:  # noqa: BLE001 - 台帳が読めなくても本体は止めない
        logger.exception("翻訳キューの台帳を読めませんでした")
    while True:
        try:
            _sample()
            if not await process_next():
                await asyncio.sleep(2.0)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("翻訳キューの係でエラー")
            await asyncio.sleep(5.0)


# ---------------------------------------------------------------- 読む（原文と訳）

def read_chunks(doc: dict, text: str, start: int, end: int | None, offset: int, limit: int) -> dict:
    """原文の塊と、覚えている訳（無ければ null）。原文はそのまま返す（訳で置き換えない）。"""
    start, end, chunks = doc_translate.plan_range(text, start, end)
    rows = []
    translated = 0
    for i, src in enumerate(chunks, 1):
        hit = doc_translate.cached(doc, src)
        shown = offset < i <= offset + limit
        english = doc_translate.is_english(src) if shown or not hit else True     # 訳があれば数えるのに判定は要らない
        if hit or not english:
            translated += 1
        if shown:
            rows.append({"i": i, "src": src, "ja": hit.get("ja") if hit else (None if english else src),
                         "model": (hit or {}).get("model", ""), "at": (hit or {}).get("at", ""),
                         "prev": (hit or {}).get("prev"), "english": english})
    return {"start": start, "end": end, "n": len(chunks), "translated": translated, "offset": offset, "chunks": rows}
