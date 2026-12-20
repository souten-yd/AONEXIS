"""外部へ出る検索語・URL の関所（秘密の会話の遮断と、案件の未公開文章の写しの検査を 1 か所に寄せる）。

- 2026-12-20 配線の統廃合 S1: patents/egress.check（案件の未公開の文章と連続 25 文字以上一致する語を止める）は特許の検索道具にしか
  掛かっておらず、Web 検索・ページ取得・Deep Research・MCP の調査へは掛かっていなかった。案件の本文を貼った会話で、LLM が
  検索語へ写し得る。外へ出る入口（research_tools の search_web・engine_search・read_page、external_search.search、
  github_research）が、通信の直前にここを呼ぶ。
- 順序は 1 つ: ① offline.ensure_external_allowed（秘密の会話・外部ガード）→ ② egress.check（案件の写し）。同じ検査を別の場所に書かない。
- 止めたときは ExternalResearchBlocked（既存の呼び手が文にして返す）。理由は利用者に分かる日本語で、語の値は含めない
  （重なりの先頭 20 字までは egress の仕様どおり理由に出る）。監査 egress.query_blocked には長さ・入口・案件 ID だけを残す。
- 検査の結果は短時間だけ覚える（日付違い・言い換えの検索で同じ語が続けて来るため）。案件が無ければ何もしない。
"""
from __future__ import annotations

import asyncio
import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

from app.security import offline

logger = logging.getLogger("control_deck.security.query_guard")

AUDIT_ACTION = "egress.query_blocked"
_TTL_S = 5.0
_recent: dict[str, tuple[float, str]] = {}      # 語 -> (時刻, 止めた理由。通ったら空)
_actor: ContextVar[tuple[int | None, str] | None] = ContextVar("query_guard_actor", default=None)


@contextmanager
def actor(user_id: int | None, resource_id: str = "") -> Iterator[None]:
    """この中で止めた記録を、この利用者・会話の監査として残す（チャットの実行が入る）。"""
    token = _actor.set((user_id, resource_id))
    try:
        yield
    finally:
        _actor.reset(token)


def _audit(what: str, text: str, case_id: int | None, who: tuple[int | None, str] | None) -> None:
    from app.audit import service as audit
    from app.database import SessionLocal
    from app.models import User

    try:
        with SessionLocal() as db:
            user = db.get(User, who[0]) if who and who[0] is not None else None
            audit.record(db, AUDIT_ACTION, user=user, username="" if user else "assistant", resource_type="egress",
                         resource_id=(who[1] if who else "") or "*", result="denied",
                         metadata={"what": what, "query_chars": len(text or ""), "case_id": case_id})
    except Exception:  # noqa: BLE001 - 記録の失敗で止める・通すの判断を変えない
        logger.warning("外部へ出る語の遮断の監査を残せませんでした", exc_info=True)


def _inspect(text: str, what: str, who: tuple[int | None, str] | None) -> str:
    """案件の未公開の文章の写しがあれば、止める理由の文。無ければ空。"""
    now = time.monotonic()
    hit = _recent.get(text)
    if hit and now - hit[0] < _TTL_S:
        return hit[1]
    from app.patents import egress

    reason = ""
    try:
        egress.check(text, None)
    except egress.QueryBlocked as blocked:
        reason = (f"{blocked.reason}。未公開の文章をそのまま検索語・URL にせず、公開されている技術用語に言い換えてください")
        _audit(what, text, blocked.case_id, who)
    if len(_recent) > 256:
        _recent.clear()
    _recent[text] = (now, reason)
    return reason


def ensure_query_allowed(text: str, what: str) -> None:
    """外へ出る語・URL の関所（同期）。止めるなら ExternalResearchBlocked。"""
    offline.ensure_external_allowed(what)
    text = str(text or "").strip()
    if not text:
        return
    reason = _inspect(text, what, _actor.get())
    if reason:
        raise offline.ExternalResearchBlocked(reason)


async def aensure_query_allowed(text: str, what: str) -> None:
    """非同期の入口用。案件の照合（DB を読む）は別スレッドで行う。"""
    offline.ensure_external_allowed(what)
    text = str(text or "").strip()
    if not text:
        return
    who = _actor.get()
    reason = await asyncio.to_thread(_inspect, text, what, who)
    if reason:
        raise offline.ExternalResearchBlocked(reason)
