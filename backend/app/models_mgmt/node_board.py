"""推論ノードの出来事を、分散の掲示板（Noesis が正本）へ書く（2026-12-19 利用者「Noesis の掲示板を共有して、Nexarch の仕事共有などの機能もあったはず」）。

段 1（この版）: 出来事の書き込み。
- ノードの代理は標準ライブラリだけで板の鍵を持たない。**メインサーバーが代わりに書く**（送り箱 board/outbox。Noesis に届くまで残り、uid で冪等）。
- 書くのは kind=machine（Noesis の板の既存の種類。role は post だけ・必須の欄なし）の**状態の札だけ**: 起きた・寝た（眠らせた）・
  ゲーム・配信の始まりと終わり・更新した・戻した・失敗・異常の再起動。本文は事象の名前・ノードの名前と id・版・短い理由の符号だけ。
  守る資料（秘密・local_only の本・規格）・プロンプト・ログの本体は載せない。区分は public（ControlDeck の公開リポジトリと同じ）。秘密らしい値は guard で落とす。
- Noesis とつないでいない機械では何もしない（送り箱に溜めない）。

段 2（板の仕事を、空いているノードが受ける）は作らない（2026-12-28）。機械を選ぶのは今ある配り方（placement・node_router・Nexarch の配り手）で、
板の受け持ちは頼んだ側の配り手が持つ（board/swarm_claim。docs/design-board-and-cli.md 2.3）。呼ばれていなかった土台 `task_candidates` は消した。
"""
from __future__ import annotations

import logging
import time

logger = logging.getLogger("control_deck.models.node_board")

# 板へ書く出来事（代理の出来事の名前とメインサーバーの名前）。ほかの名前は書かない（決まった種類の書き込みだけ参加する）
EVENTS = ("woke", "wake_failed", "wake_limited", "power_suspend", "power_poweroff", "power_reboot", "power_failed",
          "game_start", "game_end", "streaming_start", "streaming_end",
          "update_requested", "update_ok", "update_rolled_back", "update_failed", "loop_rollback", "loop_no_lkg", "start_limit",
          "child_restart", "child_giveup", "memory_low", "agent_start", "lkg", "model_added", "model_removed",
          "task_aborted")        # 振り分けた仕事が中断・失敗した（ゲーム開始・時間切れ・429 など。2026-12-21 用途の割り当て）
DETAIL_KEYS = ("reason", "from", "to", "crashes", "app_id", "action", "model", "abnormal", "restarts", "available_mb", "lkg", "version",
               "force", "dev", "waited_s", "method")


def _enabled() -> bool:
    try:
        from app.news import hub_link

        return hub_link.linked()
    except Exception:  # noqa: BLE001
        return False


def post_of(node: dict, event: str, detail: dict | None = None, *, uid: str = "", ts: str = "") -> dict | None:
    """板へ書く 1 件（純粋な関数）。決まった出来事でなければ None。"""
    if event not in EVENTS:
        return None
    body: dict = {"event": f"node_{event}", "machine": str(node.get("name") or node.get("id"))[:60], "node_id": str(node.get("id"))[:31],
                  "node_kind": str(node.get("kind") or "")[:20], "work": f"node:{str(node.get('id'))[:31]}"}
    for k, v in (detail or {}).items():
        if k in DETAIL_KEYS and isinstance(v, (str, int, float, bool)) and not isinstance(v, bytes):
            body[k] = v[:60] if isinstance(v, str) else v
    stamp = ts or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return {"uid": (uid or f"node-{node.get('id')}-{event}-{time.time_ns()}")[:64], "kind": "machine", "sens": "public", "schema_v": 1,
            "author": {"cli": "controldeck", "role": "node"}, "body": body, "refs": [], "task_uid": None, "thread": "", "ts": stamp}


def emit(node: dict, event: str, detail: dict | None = None, *, uid: str = "") -> bool:
    """送り箱へ入れる（Noesis とつないでいるときだけ）。入れたら True。失敗しても呼び出し元を止めない。"""
    post = post_of(node, event, detail, uid=uid)
    if post is None or not _enabled():
        return False
    try:
        from app.board import guard, outbox

        guard.check_secret(guard.strings(post["body"]))
        return outbox.enqueue(post)
    except Exception as exc:  # noqa: BLE001 - 板の不調でノードの操作を止めない
        logger.info("ノードの出来事を板へ書けませんでした: %s", str(exc)[:120])
        return False
