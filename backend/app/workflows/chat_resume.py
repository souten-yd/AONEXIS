"""AI アシスタントの中断を整理し、利用者が続けられるようにする。

起動時と定期見回りは孤立した応答を中断として整理する。
保存された記録だけで処理を再開せず、利用者の確認と認可がある
POST .../resume-turn の経路に限定する。既存の設定・記録形式は維持する。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.database import SessionLocal, get_db
from app.jobs import service as jobs
from app.jsonfile import write_json
from app.models import ChatMessage, Conversation, User
from app.security.deps import require_permission
from app.workflows import chat_persist as cp

logger = logging.getLogger("control_deck.chat_resume")

router = APIRouter()   # prefix・tags は取り込む側（chat_persist の router）が付ける

MAX_AUTO_ATTEMPTS = 2            # 同じ回を自動で再開する上限
MAX_TOTAL = 6                    # 計画した更新の再起動を数えない代わりの、全体の上限
AUTO_MAX_AGE_SECONDS = 24 * 3600     # これより古い中断は自動では再開しない（利用者はもう見ていない）
RECORD_MAX_AGE_SECONDS = 7 * 24 * 3600   # 確認待ちの記録を残す期間
START_DELAY_SECONDS = 20.0       # 起動直後は他の立て直し（作業場・Job）が終わるのを待つ
_NAME_RE = re.compile(r"[A-Za-z0-9]{1,32}")

# OpenCode の道具のうち、読むだけで外へ何も変えないもの（これが「実行中」で止まっても自動で続けてよい）
READ_ONLY_CODE_TOOLS = frozenset({
    "read", "glob", "grep", "list", "ls", "webfetch", "websearch", "codesearch", "todoread", "todo_read", "lsp",
})
# チャットの回で、済ませてしまうと二重に実行できない道具（OpenCode へ引き継ぐ・画像を生成する）
SIDE_EFFECT_CHAT_TOOLS = frozenset({"hand_off_to_opencode"})


def _root() -> Path:
    from app.config import data_dir

    return data_dir() / "chat_resume"


def _records_dir() -> Path:
    path = _root() / "records"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


# ---- 利用者ごとの設定 ----

def _prefs_path() -> Path:
    return _root() / "prefs.json"


def _read_prefs() -> dict:
    try:
        value = json.loads(_prefs_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def get_enabled(user_id: int | None) -> bool:
    """自動で再開するか（既定は入。2026-12-19 利用者）。"""
    if user_id is None:
        return True
    entry = (_read_prefs().get("users") or {}).get(str(user_id))
    if isinstance(entry, dict) and isinstance(entry.get("enabled"), bool):
        return entry["enabled"]
    return True


def set_enabled(user_id: int, enabled: bool) -> None:
    prefs = _read_prefs()
    users = prefs.get("users") if isinstance(prefs.get("users"), dict) else {}
    users[str(user_id)] = {"enabled": bool(enabled)}
    write_json(_prefs_path(), {"users": users}, make_parents=True)


class PrefBody(BaseModel):
    enabled: bool


@router.get("/auto-resume")
def get_auto_resume(user: User = Depends(require_permission("workflows.run"))):
    """この利用者の「更新・再起動の後に自動で再開する」の設定。"""
    return {"enabled": get_enabled(user.id)}


@router.put("/auto-resume")
def put_auto_resume(body: PrefBody, request: Request, user: User = Depends(require_permission("workflows.run")),
                    db: Session = Depends(get_db)):
    set_enabled(user.id, body.enabled)
    audit.record(db, "chat.auto_resume_setting", user=user, resource_type="chat", resource_id=str(user.id),
                 request=request, metadata={"enabled": body.enabled})
    return {"enabled": body.enabled}


# ---- 再開の記録 ----

def _record_path(assistant_id: str) -> Path | None:
    if _NAME_RE.fullmatch(assistant_id or "") is None:
        return None
    return _records_dir() / f"{assistant_id}.json"


def save_record(assistant_id: str, *, conv_id: str, user_message_id: str, owner_user_id: int | None,
                body, resume: dict | None) -> None:
    """回の送り方を残す（本文・system は残さない。本文は DB の発言から読む）。書けなくても回は続ける。"""
    path = _record_path(assistant_id)
    if path is None:
        return
    resume = resume or {}
    try:
        dump = body.model_dump(exclude={"content", "system"})
        write_json(path, {
            "assistant_id": assistant_id, "conv_id": conv_id, "user_message_id": user_message_id,
            "owner_user_id": owner_user_id, "body": dump,
            "chain": resume.get("chain") or assistant_id, "attempts": int(resume.get("attempts") or 0),
            "total": int(resume.get("total") or 0),
            "created_at": float(resume.get("created_at") or time.time()), "handled": False,
        }, make_parents=True, indent=None)
    except (OSError, TypeError, ValueError):
        logger.warning("再起動からの再開の記録を書けませんでした", exc_info=True)


def discard(assistant_id: str) -> None:
    path = _record_path(assistant_id)
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("再起動からの再開の記録を消せませんでした")


def load_record(assistant_id: str) -> dict | None:
    path = _record_path(assistant_id)
    if path is None or path.is_symlink():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and doc.get("assistant_id") == assistant_id else None


def _mark_handled(rec: dict) -> None:
    path = _record_path(rec["assistant_id"])
    if path is not None and path.exists():
        try:
            write_json(path, {**rec, "handled": True}, make_parents=True, indent=None)
        except OSError:
            logger.warning("再開の記録を更新できませんでした", exc_info=True)


def list_records() -> list[dict]:
    out: list[dict] = []
    try:
        entries = sorted(_records_dir().iterdir())
    except OSError:
        return out
    for path in entries:
        if path.suffix != ".json" or path.name.startswith(".") or path.is_symlink():
            continue
        rec = load_record(path.stem)
        if rec is None:
            discard(path.stem)
            continue
        out.append(rec)
    return out


# ---- 判断 ----

def classify(mode: str, meta: dict) -> tuple[bool, str]:
    """自動で再開してよいか（True なら二重に実行して困る副作用が無い）。理由は画面に出す。"""
    if mode == "code":
        for item in meta.get("permissions") or []:
            if isinstance(item, dict) and item.get("status") in ("pending", "expired"):
                return False, "許可の確認を待っている途中でした"
        for tool in meta.get("tools") or []:
            if not isinstance(tool, dict) or tool.get("status") != "running":
                continue
            name = str(tool.get("name") or "").lower()
            if name == "question":
                return False, "質問の答えを待っている途中でした"
            if name not in READ_ONLY_CODE_TOOLS:
                return False, f"操作（{name or '不明'}）の途中で止まりました。済んだか確かめてから続けてください"
        return True, ""
    for record in meta.get("tools") or []:
        if isinstance(record, dict) and str(record.get("name") or "") in SIDE_EFFECT_CHAT_TOOLS:
            return False, "OpenCode への引き継ぎを済ませた回でした"
    try:
        from app.workflows import assistant_image_sources

        media = assistant_image_sources.MEDIA_TOOL_NAME
    except Exception:  # noqa: BLE001
        media = ""
    if media and any(isinstance(r, dict) and r.get("name") == media for r in meta.get("tools") or []):
        return False, "画像の生成を済ませた回でした"
    return True, ""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _set_marker(message_id: str, marker: dict) -> None:
    with SessionLocal() as db:
        row = db.get(ChatMessage, message_id)
        if row is None:
            return
        meta = cp._meta_of(row)
        meta["auto_resume"] = marker
        row.meta_json = json.dumps(meta, ensure_ascii=False)
        db.commit()


def _ctx(rec: dict, marker: dict, *, reuse: bool, attempts: int, total: int) -> dict:
    return {"reuse": reuse, "user_message_id": rec["user_message_id"], "assistant_id": rec["assistant_id"],
            "chain": rec.get("chain") or rec["assistant_id"], "attempts": attempts, "total": total,
            "created_at": rec.get("created_at"), "marker": marker}


async def _run_resume(db: Session, row: ChatMessage, rec: dict | None, owner: User, *, marker: dict,
                      attempts: int, total: int) -> dict:
    """利用者の確認後に 1 つの回を再開する。戻り値は send と同じ形。"""
    meta = cp._meta_of(row)
    mode = str((rec or {}).get("body", {}).get("mode") or meta.get("mode") or "chat")
    if mode == "code" or meta.get("mode") == "code":
        ctx = {"chain": (rec or {}).get("chain") or row.id, "attempts": attempts, "total": total,
               "created_at": (rec or {}).get("created_at"), "marker": marker}
        return await cp.resume_opencode_turn(row.conversation_id, cp.ResumeBody(message_id=row.id), owner, db, ctx=ctx)
    if rec is None:
        raise HTTPException(status_code=409, detail="再開に必要な記録がありません（古い回です）。もう一度送ってください")
    conv = db.get(Conversation, row.conversation_id)
    user_msg = db.get(ChatMessage, rec["user_message_id"])
    if conv is None or conv.owner_user_id != owner.id or user_msg is None or user_msg.conversation_id != conv.id:
        raise HTTPException(status_code=404, detail="会話が見つかりません")
    later = db.query(ChatMessage.id).filter(
        ChatMessage.conversation_id == conv.id, ChatMessage.created_at > row.created_at).first()
    if later is not None:
        raise HTTPException(status_code=409, detail="この後にやり取りが続いているので、再開しません")
    body = cp.SendBody(**{**rec["body"], "content": user_msg.content})
    return await cp._start_send(db, conv, body, owner.id,
                                resume=_ctx(rec, marker, reuse=True, attempts=attempts, total=total))


async def _handle(rec: dict) -> str:
    """1 件の記録を判断し、確認なしには再開しない。戻り値は結果の短い語（試験・ログ用）。"""
    assistant_id = rec["assistant_id"]

    def read() -> dict | None:
        with SessionLocal() as db:
            row = db.get(ChatMessage, assistant_id)
            conv = db.get(Conversation, row.conversation_id) if row is not None else None
            if row is None or conv is None or conv.owner_user_id != rec.get("owner_user_id"):
                return None
            live = jobs.get(row.job_id) if row.job_id else None
            return {"status": row.status, "created_at": row.created_at, "meta": cp._meta_of(row),
                    "alive": live is not None and live.status in ("queued", "running")}

    state = await asyncio.to_thread(read)
    if state is None:
        await asyncio.to_thread(discard, assistant_id)
        return "gone"
    if state["alive"]:
        return "alive"
    if state["status"] in ("completed", "canceled"):
        await asyncio.to_thread(discard, assistant_id)
        return "settled"
    if rec.get("handled"):
        if time.time() - float(rec.get("created_at") or 0) > RECORD_MAX_AGE_SECONDS:
            await asyncio.to_thread(discard, assistant_id)
        return "handled"
    if time.time() - float(rec.get("created_at") or 0) > AUTO_MAX_AGE_SECONDS:
        await asyncio.to_thread(discard, assistant_id)
        return "stale"
    if state["status"] == "generating":
        # 強制終了で止まった回。中断として終わらせる（作業場の立て直しが先に済ませていればそのまま）
        def interrupt() -> None:
            with SessionLocal() as db:
                row = db.get(ChatMessage, assistant_id)
                if row is not None and row.status == "generating":
                    row.status, row.error = "interrupted", "ControlDeck の再起動で中断しました"
                    db.commit()

        await asyncio.to_thread(interrupt)

    owner_id = rec.get("owner_user_id")
    if not get_enabled(owner_id):
        await asyncio.to_thread(discard, assistant_id)
        return "off"            # 設定が切: interrupted のまま（印も付けない）

    # Fail closed at the shared background entry. There is no authenticated current
    # request here and saved mode/tool metadata cannot establish replay safety.
    # Preserve the interruption and the existing explicit, permission-checked route.
    attempts = int(rec.get("attempts") or 0)
    total = int(rec.get("total") or 0)
    marker = {"at": _now_iso(), "attempts": attempts, "state": "needs_confirm",
              "reason": "中断した作業の内容を確認してから再開してください"}
    if attempts >= MAX_AUTO_ATTEMPTS or total >= MAX_TOTAL:
        marker["state"] = "gave_up"
        marker["reason"] = "自動再開の上限に達しました。内容を確認してから再開してください"
    await asyncio.to_thread(_set_marker, assistant_id, marker)
    await asyncio.to_thread(_mark_handled, rec)
    return marker["state"]


async def resume_after_startup(delay: float | None = None) -> list[tuple[str, str]]:
    """起動の後に裏で、再起動で中断した回を整理する（lifespan が task として起こす。起動は待たせない）。"""
    await asyncio.sleep(START_DELAY_SECONDS if delay is None else delay)
    try:
        records = await asyncio.to_thread(list_records)
    except Exception:  # noqa: BLE001
        logger.exception("再起動からの再開の記録を読めませんでした")
        records = []
    if not records:
        await _startup_sweep()
        return []
    results: list[tuple[str, str]] = []
    for rec in records:
        try:
            results.append((rec["assistant_id"], await _handle(rec)))
        except Exception:  # noqa: BLE001
            logger.exception("再起動からの再開の判断に失敗しました")
    await _startup_sweep()
    return results


async def _startup_sweep() -> None:
    """記録の無い孤立（記録を始める前の版の回など）も、起動のときに締める。"""
    try:
        await sweep_orphans(confirm=False)
    except Exception:  # noqa: BLE001
        logger.exception("起動時の孤立した発言の見回りに失敗しました")


# ---- 見張り: Job が無いのに generating のまま残った発言を締める（2026-12-20 本番） ----

ORPHAN_WATCH_SECONDS = 60.0
_orphan_seen: set[str] = set()   # 前の見回りでも孤立していた発言（1 回だけ見えたものは、Job を作る途中かもしれないので待つ）


def _find_and_settle_orphans(only_ids: set[str] | None) -> list[str]:
    with SessionLocal() as db:
        ids = cp.orphan_candidates(db)
        if only_ids is not None:
            now_seen = set(ids)
            ids = [i for i in ids if i in only_ids]
            _orphan_seen.clear()
            _orphan_seen.update(now_seen - set(ids))
        rows = [row for row in (db.get(ChatMessage, i) for i in ids) if row is not None]
        return cp.settle_orphans(db, rows)


async def sweep_orphans(*, confirm: bool = True) -> list[tuple[str, str]]:
    """孤立した generating の発言を interrupted として締め、再開の記録があれば利用者の確認待ちにする。

    confirm=True（定期の見回り）は、2 回続けて孤立していた発言だけ締める。起動直後は Job がメモリに 1 つも無いので
    confirm=False で、見つけたその場で締める。再開の記録が無い発言（記録を始める前の版の回など）は締めるだけ。"""
    seen = set(_orphan_seen)
    closed = await asyncio.to_thread(_find_and_settle_orphans, seen if confirm else None)
    if not confirm:
        _orphan_seen.clear()
    results: list[tuple[str, str]] = []
    for message_id in closed:
        rec = await asyncio.to_thread(load_record, message_id)
        if rec is None:
            results.append((message_id, "closed"))
            continue
        try:
            results.append((message_id, await _handle(rec)))
        except Exception:  # noqa: BLE001 - 1 件の失敗で他を止めない
            logger.exception("孤立した発言の再開の判断に失敗しました")
            results.append((message_id, "error"))
    return results


async def orphan_watch_loop() -> None:
    """定期（60 秒おき）に孤立した generating の発言を探して締める。見張りが落ちても会話を止めない。"""
    while True:
        await asyncio.sleep(ORPHAN_WATCH_SECONDS)
        try:
            await sweep_orphans()
        except Exception:  # noqa: BLE001
            logger.exception("孤立した発言の見回りに失敗しました")


# ---- 利用者の確認の後の再開（「止まりました。再開しますか」→「再開する」） ----

class ResumeTurnBody(BaseModel):
    message_id: str


@router.post("/conversations/{conv_id}/resume-turn", status_code=201)
async def resume_turn(conv_id: str, body: ResumeTurnBody, request: Request,
                      user: User = Depends(require_permission("workflows.run")), db: Session = Depends(get_db)):
    """再起動で中断した回を、利用者の確認のあとで再開する（自動の再開の上限・副作用の確認待ちを越える）。"""
    conv = db.get(Conversation, conv_id)
    if conv is None or conv.owner_user_id != user.id:
        raise HTTPException(status_code=404, detail="会話が見つかりません")
    row = db.get(ChatMessage, body.message_id)
    if row is None or row.conversation_id != conv_id or row.role != "assistant":
        raise HTTPException(status_code=404, detail="メッセージが見つかりません")
    if row.status not in ("interrupted", "failed"):
        raise HTTPException(status_code=409, detail="この回は中断していません")
    rec = await asyncio.to_thread(load_record, row.id)
    attempts = int((rec or {}).get("attempts") or 0)
    marker = {"state": "resumed", "at": _now_iso(), "attempts": attempts + 1, "manual": True,
              "how": "continue" if cp._meta_of(row).get("mode") == "code" else "rerun"}
    result = await _run_resume(db, row, rec, user, marker=marker, attempts=attempts + 1,
                               total=int((rec or {}).get("total") or 0) + 1)
    audit.record(db, "chat.resume_turn", user=user, resource_type="conversation", resource_id=conv_id,
                 request=request, metadata={"message_id": body.message_id})
    return {**result, "reused": bool(rec) and cp._meta_of(row).get("mode") != "code"}
