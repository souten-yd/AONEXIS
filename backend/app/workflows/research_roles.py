"""Deep Research 段 5「役割」: 段ごとにモデルを選ぶ（設定 dr_roles・既定 切。docs/PLAN-deepresearch-product-level.md）。

並列が伸びるモデル（Sly-Radiance など）には検索の語の生成（search）・資料の抜き出し（extract）・照合（verify）、
質の要るモデルには執筆（write）。空の役割は今のモデル。守る資料・秘密の会話では、ローカルでないモデルは使わず今のモデルへ戻す。
指定したモデルの呼び出しが失敗したら、その役割は今のモデルでやり直す（調査を止めない）。
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable

from app.workflows.research_keys import ROLES

Complete = Callable[..., Awaitable[str]]


def usable_roles(configured: dict[str, str], base_url: str, model: str, *, local_only: bool) -> tuple[dict[str, str], list[str]]:
    """今のモデルと違う指定だけを残す。local_only のときはローカルでないものを外す。返り値は (使う役割, 外した理由)。"""
    from app.knowledge import protection
    from app.knowledge import access_gate

    out: dict[str, str] = {}
    notes: list[str] = []
    for role in ROLES:
        name = str(configured.get(role) or "").strip()
        if not name or name == model:
            continue
        if local_only and not access_gate.is_local_endpoint(base_url, name):
            notes.append(f"{role}: {name} はローカルのモデルではないため、今のモデルを使います")
            continue
        out[role] = name
    return out, notes


def with_fallback(primary: Complete, fallback: Complete, stats: dict, role: str) -> Complete:
    """primary が失敗したら fallback で 1 回やり直す。失敗の回数は stats["fallbacks"][role] に残す。"""
    async def call(*args, **kwargs) -> str:
        try:
            return await primary(*args, **kwargs)
        except Exception:  # noqa: BLE001  指定モデルの不調で調査を止めない
            stats.setdefault("fallbacks", {}).setdefault(role, 0)
            stats["fallbacks"][role] += 1
            return await fallback(*args, **kwargs)
    return call
