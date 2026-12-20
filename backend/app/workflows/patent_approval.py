"""AI アシスタントの特許検索（patent_search）の承認を、画面のカードで取りサーバーが印を持つ（2026-12-20 配線の統廃合 S2）。

- 以前は承認の真偽をモデルが自分で付ける引数（approved=true）で判定していた。モデルは利用者の承認なしに true を書ける。
- 今は: 承認が無い呼び出しは外へ送らず、回答の meta.patent_approvals に承認待ちのカード（検索語つき）を作って画面へ出す。
  利用者がカードを押す（POST /chat/conversations/{id}/patent-approval）と、サーバーが会話・回答・検索語に結び付いた
  1 回きりの承認（approved）を持つ。次に同じ会話で同じ検索語の patent_search が呼ばれたとき 1 回だけ使われ（used）、
  それ以外（別の語・別の会話・使用済み・期限切れ）では使えない。モデルの引数 approved は見ない。
- 承認・拒否・使用は監査 patent.search_approval / patent.search_tool に残す（語は残さず、長さと結果だけ）。
- MCP（agent_mcp の patent_search）は別の道（OpenCode 側。引数の approved を見て egress.check と監査を通る）。
"""
from __future__ import annotations

import json
import time
import unicodedata
import uuid

from fastapi import HTTPException
from sqlalchemy import select

from app.audit import service as audit
from app.database import SessionLocal
from app.models import ChatMessage, Conversation, User

KEY = "patent_approvals"
TTL_S = 6 * 3600
SCAN_MESSAGES = 40


def norm(query: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(query or "")).lower().split())


def new_card(query: str) -> dict:
    return {"id": uuid.uuid4().hex[:16], "query": str(query or "")[:200], "status": "pending", "at": time.time()}


def _meta(row: ChatMessage) -> dict:
    try:
        value = json.loads(row.meta_json or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _fresh(item: dict) -> bool:
    return time.time() - float(item.get("at") or 0) <= TTL_S


def _owned_conversation(db, conv_id: str, user_id: int | None) -> Conversation:
    conv = db.get(Conversation, conv_id)
    if conv is None or user_id is None or conv.owner_user_id != user_id:
        raise HTTPException(status_code=404, detail="会話が見つかりません")
    return conv


def consume(conv_id: str, user_id: int | None, query: str) -> bool:
    """この会話・この検索語で承認済み（approved・期限内）のカードを 1 回だけ使う（used にする）。使えたら True。"""
    want = norm(query)
    if not want or not conv_id:
        return False
    with SessionLocal() as db:
        try:
            _owned_conversation(db, conv_id, user_id)
        except HTTPException:
            return False
        rows = db.execute(select(ChatMessage).where(ChatMessage.conversation_id == conv_id, ChatMessage.role == "assistant")
                          .order_by(ChatMessage.created_at.desc()).limit(SCAN_MESSAGES)).scalars().all()
        for row in rows:
            meta = _meta(row)
            for item in meta.get(KEY) or []:
                if isinstance(item, dict) and item.get("status") == "approved" and _fresh(item) and norm(item.get("query")) == want:
                    item["status"] = "used"
                    row.meta_json = json.dumps(meta, ensure_ascii=False)
                    db.commit()
                    return True
    return False


def decide(conv_id: str, message_id: str, approval_id: str, decision: str, user_id: int) -> dict:
    """利用者がカードを押した結果を、サーバーの印にする。pending のカードだけ・生成が終わった回答だけ。"""
    with SessionLocal() as db:
        conv = _owned_conversation(db, conv_id, user_id)
        if conv.confidential_at is not None:
            raise HTTPException(status_code=409, detail="秘密の会話では外の特許検索へ語を送れません")
        row = db.get(ChatMessage, message_id)
        if row is None or row.conversation_id != conv_id or row.role != "assistant":
            raise HTTPException(status_code=404, detail="メッセージが見つかりません")
        if row.status == "generating":
            raise HTTPException(status_code=409, detail="回答の生成が終わってから押してください")
        meta = _meta(row)
        item = next((i for i in meta.get(KEY) or [] if isinstance(i, dict) and i.get("id") == approval_id), None)
        if item is None or item.get("status") != "pending" or not _fresh(item):
            raise HTTPException(status_code=409, detail="この承認はもう答えられません")
        item["status"] = "approved" if decision == "approve" else "rejected"
        row.meta_json = json.dumps(meta, ensure_ascii=False)
        db.commit()
        return {"status": item["status"], "query_chars": len(str(item.get("query") or ""))}


def audit_event(action: str, user_id: int | None, conv_id: str, *, result: str = "success", metadata: dict | None = None,
                request=None) -> None:
    """監査（語そのものは残さない。metadata は長さ・承認の有無・結果だけを渡す）。"""
    with SessionLocal() as db:
        user = db.get(User, user_id) if user_id is not None else None
        audit.record(db, action, user=user, username="" if user else "assistant", resource_type="conversation",
                     resource_id=conv_id or "*", result=result, request=request, metadata=metadata or {})


def expire_pending(meta: dict) -> bool:
    """孤立した回答を締めるとき、答え待ちのカードを時間切れにする。"""
    changed = False
    for item in meta.get(KEY) or []:
        if isinstance(item, dict) and item.get("status") == "pending":
            item["status"] = "expired"
            changed = True
    return changed
