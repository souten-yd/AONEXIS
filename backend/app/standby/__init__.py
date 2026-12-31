"""控え（ミラー）と交代。司令塔が止まったとき、もう 1 台の AONEXIS が会話・知識・Workflow・Project Lab を引き継ぐ（docs/design-standby.md）。

manifest  写す物・写さない物の一覧        snapshot  写しを作る側            incoming  写しを受ける側（2 世代）
role      役（表・控え）と、止める物      swap      入れ替え（起動時に行う）  leftover  取り残された会話
link      司令塔の側（許可・写す・戻す・予定）  peer  控えの側（許可・受け取り・交代）  router  口
"""
from __future__ import annotations

from functools import lru_cache
from typing import Any


@lru_cache
def _schema() -> str:
    from app.database.migrations import head_revision

    return head_revision()


def facts() -> dict[str, Any]:
    """相手と見くらべる、この機械の版・役。版か DB の形が違う間は写さない。"""
    from app.models_mgmt.node_status import lender_name
    from app.security import crypto
    from app.standby import role

    state = role.load()
    mine = role.instance_id() if state["peer"] else ""         # 控えを決めていない機械には、記録を作らない
    return {**lender_name(), "schema": _schema(), "role": state["role"], "epoch": state["epoch"], "instance_id": mine, "home": state["home"] or mine,
            "key": crypto.key_id(crypto.current_key()), "shared_until": state["shared_until"]}


def addons_here() -> list[str]:
    """表のとき、この機械で動かしている Add-on（借りている物は、貸した機械の物なので入れない）。控えのときは空。"""
    from app.addons import registry
    from app.standby import role

    return [item["id"] for item in registry.list_addons() if item["enabled"] and not item["machine"]] if role.load()["role"] == "active" else []


def same_version(theirs: dict[str, Any]) -> bool:
    mine = facts()
    return all(theirs.get(name) == mine[name] for name in ("version", "schema"))


def knows_schema(revision: str) -> bool:
    """この DB の形から、いまの形へ進められるか（同じか、この版が知っている古い形）。"""
    from app.database.migrations import knows

    return knows(revision)
