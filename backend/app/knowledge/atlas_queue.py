"""手元の本（ControlDeck の資料集 books など）を Atlas の処理へ流す台帳と係（計画 §11.1・§11.3）。

台帳の形は translate_queue と同じ（状態 queued・running・paused・yielded・stopped・done・failed・再起動の再開・前景への道譲り）。台帳の実体は atlas_store。
- **区分を引き継ぐ**: 判定シート（policy_sheet.read）の決定を読み、手元の LLM が許されない資料（購入した規格など）は入れない。文書の ai_use・機密は台帳の項目に写す。
  local_only・機密（買った本は book＝機密・local_only）は**手元の LLM だけ**（atlas_llm は手元の宛先しか持たない）。**結果は ControlDeck の文書の meta.atlas に置き、Noesis へは送らない**
  （このモジュールは hub_link を import しない。試験が確かめる）。
- 選別（P1.5）→ P2（分割・現代語の層）→ P3（概念・知識の項目）。判定が include でない本は選別で止まる（done・note=選別の判定）。
- 段の版（stages.atlas_stale）が同じなら飛ばし、違う段から後ろだけ作り直す。`./deck.sh atlas backfill` が既存の文書を台帳へ積む。
- 前景（対話・調査）が LLM を使っている間は待避する（atlas_llm.wait_idle）。
"""
from __future__ import annotations

import asyncio
import logging
import time

from app.knowledge import atlas_chunks, atlas_llm, atlas_store, atlas_worker, documents, policy_sheet, stages, store

logger = logging.getLogger("control_deck.knowledge.atlas_queue")

DEFAULT_COLLECTIONS = ("books",)
IDLE_WAIT = 3600.0
RESCAN_SECONDS = 300.0      # 待ちが無いときの見回りの間隔。足されたときは _notify が起こすので、これは別の道（CLI の backfill など別のプロセス）で足された分の拾い直し
_task: asyncio.Task | None = None
_wake: asyncio.Event | None = None
_wake_loop: asyncio.AbstractEventLoop | None = None


def _notify() -> None:
    """待ちが足されたとき、眠っている係を起こす（どのスレッドからでも呼べる。係が動いていなければ何もしない）。"""
    loop, event = _wake_loop, _wake
    if loop is None or event is None:
        return
    try:
        loop.call_soon_threadsafe(event.set)
    except RuntimeError:      # ループがもう閉じている
        pass


class QueueError(RuntimeError):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def refuse_reason(doc: dict) -> str | None:
    """入れてはいけない理由（日本語）。入れてよければ None。方針を読むだけ（資料の扱いはここで決めない）。"""
    if not policy_sheet.read(doc).get("local_llm"):          # 判定シートの決定を読むだけ（手元の LLM も不可なら入れない）
        return "この資料は利用条件により AI に入力できません（判定シート: 手元の LLM も不可）"
    return None


def _book_info(doc: dict, text: str) -> dict:
    book = (doc.get("meta") or {}).get("book") or {}
    year = book.get("year") or (doc.get("meta") or {}).get("year")
    authors = book.get("authors") or ([book["author"]] if book.get("author") else [])
    toc = [t for t in (book.get("toc") or []) if isinstance(t, (dict, str))]
    return {"title": doc.get("title") or book.get("title") or "", "authors": [str(a) for a in authors][:8], "year": int(year) if str(year or "").isdigit() else None,
            "ndc": str(book.get("ndc") or ""), "ndlsh": [], "toc": toc, "opening": text[:atlas_worker.OPENING_CHARS]}


def enqueue(ref: str, *, force: bool = False) -> dict:
    """台帳へ積む（冪等）。済んだ段の版が今と同じなら何もしない（force で全部やり直し）。戻り {"key", "state", "stages_todo", "reason"}。"""
    doc = documents.get_document(ref)
    why = refuse_reason(doc)
    if why:
        raise QueueError(why, 422)
    done = ((doc.get("meta") or {}).get("atlas") or {}).get("stages") or {}
    todo = list(stages.ATLAS_ORDER) if force else stages.atlas_stale(done, atlas_worker.versions())
    cur = atlas_store.get(ref)
    if cur and cur["state"] in atlas_store.ACTIVE:
        return {"key": ref, "state": cur["state"], "stages_todo": todo, "reason": "すでに台帳にあります"}
    if not todo:
        return {"key": ref, "state": "done", "stages_todo": [], "reason": "済んだ段の版が今と同じです"}
    atlas_store.upsert(ref, source="local", title=str(doc.get("title") or ref)[:200], state="queued", error="", note="", todo=todo, force=bool(force),
                       sensitivity=str(doc.get("sensitivity") or "confidential"), ai_use=str(doc.get("ai_use") or "local_only"),
                       collection=str(doc.get("collection") or ""))
    _notify()
    return {"key": ref, "state": "queued", "stages_todo": todo, "reason": ""}


def backfill(collection: str = "", kind: str = "", *, dry_run: bool = False) -> dict:
    """既存の文書を台帳へ積む（選別から通す）。collection 省略は books。kind は資料集の種類（book など）。dry_run は積まずに数える。"""
    wanted = {c.strip() for c in collection.split(",") if c.strip()} or ({} if kind else set(DEFAULT_COLLECTIONS))
    out = {"collections": [], "documents": 0, "queued": 0, "up_to_date": 0, "refused": 0, "already": 0, "dry_run": dry_run}
    for col in store.list_collections():
        if (wanted and col["collection"] not in wanted) or (kind and col["kind"] != kind) or col["kind"] in ("trash", "conversation"):
            continue
        out["collections"].append(col["collection"])
        for d in store.list_documents(col["collection"]):
            ref = f"{col['shard']}:{d['id']}"
            out["documents"] += 1
            try:
                doc = documents.get_document(ref)
            except store.KnowledgeError:
                continue
            if refuse_reason(doc):
                out["refused"] += 1
                continue
            done = ((doc.get("meta") or {}).get("atlas") or {}).get("stages") or {}
            cur = atlas_store.get(ref)
            if cur and cur["state"] in atlas_store.ACTIVE:
                out["already"] += 1
            elif not stages.atlas_stale(done, atlas_worker.versions()):
                out["up_to_date"] += 1
            elif dry_run:
                out["queued"] += 1
            else:
                enqueue(ref)
                out["queued"] += 1
    return out


# ---------------------------------------------------------------- 操作

def _set(key: str, **fields) -> dict:
    out = atlas_store.upsert(key, **fields)
    if fields.get("state") == "queued":
        _notify()
    return out


def _must(key: str) -> dict:
    item = atlas_store.get(key)
    if item is None or item["source"] != "local":
        raise QueueError("その項目はありません", 404)
    return item


def pause(key: str) -> dict:
    item = _must(key)
    if item["state"] not in ("queued", "running", "yielded"):
        raise QueueError("この状態では一時停止できません")
    return _set(key, state="paused")


def resume(key: str) -> dict:
    item = _must(key)
    if item["state"] not in ("paused", "stopped", "failed"):
        raise QueueError("この状態では再開できません")
    return _set(key, state="queued", error="")


def stop(key: str) -> dict:
    item = _must(key)
    if item["state"] not in atlas_store.ACTIVE:
        raise QueueError("この状態では停止できません")
    return _set(key, state="stopped")


def include(key: str) -> dict:
    """選別で hold・exclude になった本を、人の判断で流れに戻す（取り込む）。"""
    _must(key)
    shard, doc_id = documents.parse_ref(key)

    def fn(meta: dict) -> dict:
        at = meta.setdefault("atlas", {})
        tri = dict(at.get("triage") or {})
        tri.update(verdict="include", basis="manual")
        at["triage"] = tri
        return meta
    store.update_meta(shard, doc_id, fn)
    return _set(key, state="queued", error="", note="人の判断で取り込みます", todo=["p2", "p3"], force=False)


def recover_on_start() -> int:
    n = 0
    for item in atlas_store.items(source="local", states=("running", "yielded")):
        atlas_store.upsert(item["key"], state="queued", note="再起動のあと続きから再開します")
        n += 1
    return n


# ---------------------------------------------------------------- 実行

def _save_meta(ref: str, patch: dict, stage: str | None = None) -> None:
    shard, doc_id = documents.parse_ref(ref)
    ver = atlas_worker.versions()

    def fn(meta: dict) -> dict:
        at = meta.setdefault("atlas", {})
        at.update(patch)
        if stage:
            at.setdefault("stages", {})[stage] = ver[stage]
        return meta
    store.update_meta(shard, doc_id, fn)


async def run_item(key: str) -> None:
    """1 冊を、止められるか終わるまで回す。段ごとに結果を文書の meta.atlas へ保存する。"""
    item = atlas_store.get(key)
    if item is None or item["state"] != "queued":
        return
    atlas_store.upsert(key, state="running", error="")
    meter = atlas_store.Meter()
    began = time.monotonic()
    try:
        doc = await asyncio.to_thread(documents.get_document, key)
        why = refuse_reason(doc)
        if why:
            atlas_store.upsert(key, state="failed", error=why)
            return
        text = await asyncio.to_thread(documents.document_text, key)
        info = _book_info(doc, text)
        todo = list(item.get("todo") or stages.ATLAS_ORDER)
        at = (doc.get("meta") or {}).get("atlas") or {}
        verdict = (at.get("triage") or {}).get("verdict", "")
        if "triage" in todo:
            if not await atlas_llm.wait_idle(max_wait=IDLE_WAIT):
                atlas_store.upsert(key, state="queued", note="前景が使っているため待ちに戻しました")
                return
            res = await atlas_worker.triage(info, key=key, meter=meter, rules=True)
            verdict = res["verdict"]
            await asyncio.to_thread(_save_meta, key, {"triage": {k: res.get(k) for k in ("verdict", "reason", "summary", "kinds", "fields", "basis")}}, "triage")
            if verdict != "include":
                atlas_store.upsert(key, state="done", note=f"選別: {verdict}（{res['reason'][:80]}）", stages={"triage": atlas_worker.versions()["triage"]}, metrics={"stage": meter.result()["stage"]})
                return
        elif verdict != "include":
            atlas_store.upsert(key, state="done", note=f"選別: {verdict or '未判定'}のため止まっています（取り込むに変えると続きます）")
            return
        if _stopped(key):
            return
        chunks: list[dict] = []
        if "p2" in todo or "p3" in todo:
            with meter.stage("p2"):
                chunks = await asyncio.to_thread(atlas_chunks.chunks_from_text, text, ref=key)
            summary = atlas_worker.modern_summary(chunks)
            await asyncio.to_thread(_save_meta, key, {"p2": {"split_ver": atlas_chunks.SPLIT_VER, **summary}}, "p2")
            meter.extra.update(chunks=summary["chunks"], modern_changed=summary["modern_changed"])
        if "p3" in todo and chunks:
            if _stopped(key):
                return
            items, stats = await atlas_worker.p3_extract(chunks, title_year=info["year"], key=key, meter=meter, idle_wait=IDLE_WAIT, ndc=info.get("ndc", ""))
            claims = [{k: v for k, v in it.items() if k != "_b"} | ({"status": "outdated", "reason": it["_b"]["reason"], "note": it["_b"]["note"], "decided_by": "rule"} if it.get("_b")
                                                                    else {"status": "unverified"}) for it in items]
            mentions = atlas_worker.mention_rows(items, key)
            await asyncio.to_thread(_save_meta, key, {"claims": claims[:300], "mentions": mentions[:300], "extract": {"as_of": info["year"], **stats}}, "p3")
            meter.extra.update(claims=len(claims), a_failed=stats["a_failed"], b_flagged=stats["b_flagged"], dropped=stats["dropped"])
        m = meter.result()
        m["wall_sec"] = round(time.monotonic() - began, 2)
        atlas_store.upsert(key, state="done", note="", stages=(await asyncio.to_thread(_stages_of, key)), metrics={k: v for k, v in m.items()})
    except atlas_worker.Busy:
        atlas_store.upsert(key, state="queued", note="前景が使っているため待ちに戻しました")
    except asyncio.CancelledError:
        raise      # サーバーの終了: 状態は running のまま残り、次の起動で続きから
    except (atlas_worker.JobFailed, atlas_llm.AtlasLlmError, store.KnowledgeError) as exc:
        atlas_store.upsert(key, state="failed", error=str(exc)[:300])
    except Exception as exc:  # noqa: BLE001 - 1 冊の失敗で係を落とさない
        logger.exception("Atlas の台帳の処理に失敗しました")
        atlas_store.upsert(key, state="failed", error=f"{type(exc).__name__}: {str(exc)[:200]}")


def _stages_of(key: str) -> dict:
    return (((documents.get_document(key).get("meta") or {}).get("atlas")) or {}).get("stages") or {}


def _stopped(key: str) -> bool:
    cur = atlas_store.get(key)
    return cur is None or cur["state"] not in ("running", "yielded")


async def process_next() -> bool:
    waiting = [i for i in atlas_store.items(source="local", states=("queued",))]
    if not waiting:
        return False
    item = min(waiting, key=lambda i: i["seq"])
    await run_item(item["key"])
    return True


async def queue_loop() -> None:
    """lifespan から 1 本だけ起こす常駐の係。待ちがあれば 1 冊ずつ回し、無ければ待ちが足される（_notify）まで眠る（RESCAN_SECONDS ごとの見回りだけ付く）。"""
    import os

    global _wake, _wake_loop

    if os.environ.get("CONTROL_DECK_ATLAS_LOOP", "1") == "0":
        return
    try:
        await asyncio.to_thread(recover_on_start)
    except Exception:  # noqa: BLE001
        logger.exception("Atlas の台帳を読めませんでした")
    _wake, _wake_loop = asyncio.Event(), asyncio.get_running_loop()
    try:
        while True:
            try:
                _wake.clear()      # 台帳を見る前に消す（見ている間に足された分の知らせは次の眠りで拾う）
                if not await process_next():
                    try:
                        await asyncio.wait_for(_wake.wait(), RESCAN_SECONDS)
                    except asyncio.TimeoutError:
                        pass
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("Atlas の台帳の係でエラー")
                await asyncio.sleep(10.0)
    finally:
        _wake, _wake_loop = None, None
