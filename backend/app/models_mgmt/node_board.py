"""推論ノードの出来事を、分散の掲示板（Noesis が正本）へ書く（2026-12-19 利用者「Noesis の掲示板を共有して、Nexarch の仕事共有などの機能もあったはず」）。

段 1（この版）: 出来事の書き込み。
- ノードの代理は標準ライブラリだけで板の鍵を持たない。**メインサーバーが代わりに書く**（送り箱 board/outbox。Noesis に届くまで残り、uid で冪等）。
- 書くのは kind=machine（Noesis の板の既存の種類。role は post だけ・必須の欄なし）の**状態の札だけ**: 起きた・寝た（眠らせた）・
  ゲーム・配信の始まりと終わり・更新した・戻した・失敗・異常の再起動。本文は事象の名前・ノードの名前と id・版・短い理由の符号だけ。
  守る資料（秘密・local_only の本・規格）・プロンプト・ログの本体は載せない。区分は public（ControlDeck の公開リポジトリと同じ）。秘密らしい値は guard で落とす。
- Noesis とつないでいない機械では何もしない（送り箱に溜めない）。

段 2（設計と試験の土台だけ。docs/PLAN-board-and-skills.md「ノードの仕事の共有」）: 板の仕事を、空いているノードが受ける。
`task_candidates` が「受けてよいノード」を決める純粋な関数（守る資料の区分は手元＝is_hand のノードだけ・ゲーム中や配信中は除く・起こせるなら候補）。
claim と結果の書き戻しは board/swarm_claim の流れ（claim_next・期限・延長）をそのまま使う予定で、まだ配線しない。
"""
from __future__ import annotations

import logging
import time

logger = logging.getLogger("control_deck.models.node_board")

# 板へ書く出来事（代理の出来事の名前とメインサーバーの名前）。ほかの名前は書かない（決まった種類の書き込みだけ参加する）
EVENTS = ("woke", "wake_failed", "power_suspend", "power_poweroff", "power_reboot", "power_failed",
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


# ---------------------------------------------------------------- 段 2 の土台: 板の仕事を受けてよいノード
def task_candidates(protected: bool, *, nodes_list: list[dict] | None = None) -> list[dict]:
    """板の仕事（推論）を受けてよいノード。守る資料の区分（protected）は手元（is_hand＝home_lan の条件が全部そろう）のノードだけ。
    ゲーム中・配信中・手動で使わない（busy）・無効は除く。起きているノードを先に、寝ていて起こせる（wol）ノードを後に並べる
    （node_router の第 1・第 2 候補と同じ考え方: 使えるものを先、起こすのは後）。"""
    from app.models_mgmt import nodes

    rows = nodes.list_nodes() if nodes_list is None else nodes_list
    up, asleep = [], []
    for node in rows:
        if not node.get("enabled", True) or node.get("provider") and protected:
            continue
        if protected and not nodes.is_hand(node):
            continue
        view = nodes.view(node)
        if view["status"] == "up":
            up.append(node)
        elif view["status"] in ("asleep", "waking") and nodes.can_wake(view["power"]):
            asleep.append(node)
    return up + asleep
