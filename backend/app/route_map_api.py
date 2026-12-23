"""ルートマップの API。地図の正本は route_map.py のデータで、ここはそれを JSON にして返すだけ（手で写さない）。

目的: 画面（設定の「ルートマップ」）が、全体の図・絞り込み・詳細をこの 1 本の応答から描く。
鍵の値は地図に元から入っていない（「どこに保存されるか」だけ）。管理者（settings.manage）だけが読める。
根拠: 2026-11-29 利用者「ルートマップって可視化できないか？」。
"""
from __future__ import annotations

from collections import defaultdict

from fastapi import APIRouter, Depends

from app import route_map, route_map_macos
from app.models import User
from app.platforms import host
from app.security.deps import require_permission

router = APIRouter(prefix="/route-map", tags=["route-map"])
ADMIN = require_permission("settings.manage")

CHANNEL_LABELS = {
    "api": "画面・API", "mcp": "MCP の道具", "gateway": "LLM ゲートウェイ", "tmux": "tmux への送り込み",
    "file": "ファイル・保存", "notify": "通知", "egress": "外部への通信", "relay": "中継", "subprocess": "外部プロセス",
}


def _route(r: route_map.Route) -> dict:
    return {
        "id": r.id, "src": r.src, "dst": r.dst, "channel": r.channel, "carries": r.carries,
        "guards": list(r.guards), "owner": list(r.owner), "area": r.area, "notes": r.notes,
        "callers": list(r.callers), "tools": list(r.tools), "kinds": list(r.kinds),
    }


def build() -> dict:
    """地図のデータを画面向けの形にする。同じ src・dst・channel の組（`shared`）・守りの無いルート・鍵が効く所（`lock`）も添える。"""
    groups: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for route in route_map.ROUTES:
        groups[(route.src, route.dst, route.channel)].append(route.id)
    shared = [{"src": s, "dst": d, "channel": c, "routes": ids} for (s, d, c), ids in groups.items() if len(ids) > 1]
    return {
        "nodes": [{"id": n.id, "label": n.label} for n in route_map.NODES],
        "routes": [_route(r) for r in route_map.ROUTES],
        "channels": [{"id": c, "label": CHANNEL_LABELS.get(c, c)} for c in route_map.CHANNELS],
        "guards": [{"id": k, "label": v} for k, v in route_map.GUARDS.items()],
        "areas": [{"id": k, "label": v} for k, v in route_map.AREAS.items()],
        "unguarded": [r.id for r in route_map.ROUTES if not r.guards],
        "shared": shared,
        # 鍵（会話の秘密の印）が効く所。分類と役割は route_map.py（LOCK_GUARDS・LOCK_ROLES・lock_routes）から
        "lock": {
            "guards": [{"id": k, "label": v} for k, v in route_map.LOCK_GUARDS.items()],
            "gates": [{"id": g.id, "label": g.label, "what": g.what, "guards": list(g.guards), "owner": list(g.owner)} for g in route_map.LOCK_GATES],
            "roles": [{"id": k, "label": v} for k, v in route_map.LOCK_ROLES.items()],
            "routes": [{"id": rid, "role": role, "guards": list(locks)} for rid, (role, locks) in route_map.lock_routes().items()],
        },
        "os": host.name,   # 画面の切り替えの既定（動いている OS）
        "macos": build_macos(),
    }


def build_macos() -> dict:
    """Mac での形と証拠。routes の並びには混ぜない（Linux の地図の形は変えない）。Mac だけの線は only に、routes と同じ形で入る。"""
    data = route_map_macos.load_evidence()
    return {
        "kinds": [{"id": k, "label": v} for k, v in route_map_macos.KINDS.items()],
        "levels": [{"id": k, "label": v} for k, v in route_map_macos.LEVELS.items()],
        "guard_states": [{"id": k, "label": v} for k, v in route_map_macos.GUARD_STATES.items()],
        "nodes": [{"id": n.id, "label": n.label} for n in route_map_macos.NODES],
        "only": [_route(r) for r, _ in route_map_macos.ONLY],
        "lines": {r.id: {"kind": line.kind, "how": line.how, "owner": list(line.owner), "guard": line.guard, "guard_note": line.guard_note,
                         "screen_note": line.screen_note, "evidence": route_map_macos.evidence(r.id, line, data)}
                  for r, line in route_map_macos.lines()},
    }


@router.get("")
def get_route_map(user: User = Depends(ADMIN)):
    del user
    return build()
