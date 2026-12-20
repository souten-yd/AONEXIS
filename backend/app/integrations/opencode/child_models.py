"""子エージェントが使うモデルの決め方と、同じモデルを取り合わない同時数（1 か所）。

背景（2026-12-20 本番）: 親の会話と裏の子 2 つが、同時 1 の Maya（DeepSeek）を取り合い、会話が替わるたびに
プレフィックスの再利用が 0 になって 3.5〜4.5 万トークンを読み直した（20 分で 11 回・1 回 70〜90 秒）。
OpenCode v2 の子（subagent）は常に裏で動き、同時数を決める設定は無い。そこで次の 2 本で直す。
  1. 子のモデルを選べるようにする（親と同じ・指定・自動）。別の機械（ゲーム用 PC の Radiance など、登録したノード）の
     モデルを指せば、親の GPU を取り合わない。経路は今のゲートウェイ（node_router）のまま。新しい道は作らない。
  2. 同じモデルに同時に流す子の数を、モデルのスロット数（parallel_slots）以下にする。権限プラグインが子を起こす
     ときに数を見て断る（断られた親は、先の子の結果を待ってから起こす）。

設定（provider.get_settings）:
  child_mode        "parent"（親と同じ・今の動き）/ "model"（child_model を使う）/ "auto"（親のモデルの枠が足りないとき、
                    空いているほかのモデルへ回す）
  child_model       child_mode == "model" のときのモデル名
  child_candidates  自動の候補の順番（モデル名の並び。空なら登録ノードのモデルを順に）
  child_unavailable "parent"（既定。使えなければ親のモデルへ戻す）/ "wait"（そのモデルが空くのを待つ）
役割ごとの指定（roles）があればそれが先。ここで決めるのは、指定の無い子（調査・簡易検証・最終検証・評価・ui-verifier）だけ。
守り: 秘密の会話は手元（この PC と手元と確認できたノード）のモデルだけ。caller_tier.tier_of_target で見る。
"""
from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("control_deck.opencode.child_models")

CHILD_MODES = ("parent", "model", "auto")
UNAVAILABLE_POLICIES = ("parent", "wait")
LOCAL_MACHINE = "この PC"
# ノードが使える状態（busy は他の要求で塞がっている・down / asleep / cooldown などは使えない）
_USABLE_STATUS = ("up", "unknown")


def node_model_choices() -> list[dict]:
    """画面に出す、登録ノードのモデル（alias・どの機械か）。外部（手元でない）ノードは守りの印を付ける。"""
    from app.models_mgmt import nodes

    out: list[dict] = []
    try:
        rows = nodes.list_nodes()
    except Exception:  # noqa: BLE001 - ノードの設定が読めなくても設定画面は開く
        return out
    for node in rows:
        if not node.get("enabled", True):
            continue
        for alias in node.get("models") or []:
            out.append({"alias": str(alias), "node_id": str(node.get("id") or ""), "machine": str(node.get("name") or ""),
                        "hand": bool(nodes.is_hand(node))})
    return out


def machine_of(model: str) -> str:
    """そのモデルが動く機械の名前（ノードだけが持つモデルはノード名、それ以外はこの PC）。"""
    from app.models_mgmt import nodes

    value = str(model or "").removeprefix("controldeck/")
    try:
        if value and not _is_local_instance(value):
            serving = nodes.nodes_serving(value)
            if serving:
                return "・".join(str(n.get("name") or n.get("id")) for n in serving)
    except Exception:  # noqa: BLE001
        pass
    return LOCAL_MACHINE


def _is_local_instance(alias: str) -> bool:
    from app.models_mgmt import local_llm

    try:
        return local_llm.find(alias) is not None
    except Exception:  # noqa: BLE001
        return False


def slots_for(model: str) -> int:
    """そのモデルに同時に流せる数（parallel_slots と同じ決め方。分からなければ 1）。"""
    from app.models_mgmt import parallel_slots

    item = parallel_slots.resolve_instance("", str(model or "").removeprefix("controldeck/"))
    return parallel_slots.slots_of(item) if item else 1


def shared_limit(model: str) -> int:
    """同じモデルに同時に動かしてよい子の数。会話の親に 1 つ残す（スロットが 1 なら、親が待つ前提で 1 本）。"""
    from app.models_mgmt import parallel_slots

    return parallel_slots.helper_slots(slots_for(model))


def usable_now(model: str) -> bool:
    """そのモデルを今使えるか。ノードだけが持つモデルは、持つノードのどれかが使える状態のとき。ローカルは常に可。"""
    from app.models_mgmt import nodes

    value = str(model or "").removeprefix("controldeck/")
    if not value or value == "auto" or _is_local_instance(value):
        return True
    try:
        serving = nodes.nodes_serving(value)
        if not serving:
            return False
        return any(nodes.view(n)["status"] in _USABLE_STATUS for n in serving)
    except Exception:  # noqa: BLE001 - 状態が読めないときは使えるとみなす（親へ戻して止めない）
        return True


def _hand_only(model: str) -> bool:
    """秘密の会話で使ってよいか（手元のモデルだけ）。"""
    from app.security import caller_tier

    try:
        return caller_tier.tier_of_target("", str(model or "").removeprefix("controldeck/")) == caller_tier.LOCAL
    except Exception:  # noqa: BLE001 - 判定できないものは守る側
        return False


def plan(settings: dict, parent_model: str, *, confidential: bool = False) -> dict:
    """指定の無い子が使うモデルを決める。

    返り値: {model: ""（親と同じ）またはモデル名, mode, reason（人が読む説明）, fallback（親へ戻した）, machine}。
    """
    mode = str(settings.get("child_mode") or "parent")
    if mode not in CHILD_MODES:
        mode = "parent"
    policy = str(settings.get("child_unavailable") or "parent")
    parent = str(parent_model or "").removeprefix("controldeck/")
    base = {"mode": mode, "model": "", "fallback": False, "reason": "", "machine": machine_of(parent)}
    if mode == "parent":
        return base

    def allowed(model: str) -> bool:
        return bool(model) and (not confidential or _hand_only(model))

    if mode == "model":
        target = str(settings.get("child_model") or "").strip()
        if not allowed(target):
            return {**base, "reason": "子のモデルが未設定、または秘密の会話では使えない機械のため、親と同じモデルにしました"
                    if target else ""}
        if target == parent or usable_now(target):
            return {**base, "model": target, "machine": machine_of(target), "reason": f"子は {target} で動きます"}
        if policy == "wait":
            return {**base, "model": target, "machine": machine_of(target),
                    "reason": f"{target} が今は使えません。空くのを待ちます"}
        return {**base, "fallback": True, "reason": f"{target} が今は使えないため、親のモデルへ戻しました"}

    # auto: 親のモデルの枠が足りない（同時 1）ときだけ、ほかのモデルへ回す。足りているなら親と同じ
    if slots_for(parent) > 1:
        return {**base, "reason": "親のモデルに空きの枠があるため、子も親と同じモデルです"}
    names = [str(m).strip() for m in settings.get("child_candidates") or [] if str(m).strip()]
    if not names:
        names = [c["alias"] for c in node_model_choices()]
    for name in names:
        if name == parent or not allowed(name) or not usable_now(name):
            continue
        return {**base, "model": name, "machine": machine_of(name), "reason": f"親のモデルが同時 {slots_for(parent)} のため、子は {name} へ回します"}
    return {**base, "fallback": True,
            "reason": "親のモデルが同時 1 で、回せる別のモデルが無いため、子は 1 つずつ順に動かします"}


def apply_to_roles(role_models: dict[str, str], explicit: set[str], decision: dict) -> dict[str, str]:
    """役割ごとのモデルへ、子のモデルの決定を重ねる（役割で明示された物は変えない）。"""
    model = decision.get("model") or ""
    if not model:
        return role_models
    out = dict(role_models)
    for role in ("research", "quick_check", "final_check", "evaluate"):
        if role not in explicit:
            out[role] = model
    return out


def limits_for(agent_models: dict[str, str], parent_model: str) -> dict[str, Any]:
    """権限プラグインへ渡す形: {agents: {名前: モデル}, limits: {モデル: 同時の上限}}。モデルが空の子は親のモデル。"""
    parent = str(parent_model or "").removeprefix("controldeck/")
    agents = {name: (str(model or "").removeprefix("controldeck/") or parent) for name, model in agent_models.items()}
    limits = {model: shared_limit(model) for model in sorted(set(agents.values()))}
    return {"agents": agents, "limits": limits}


def waiting_state(model: str) -> dict | None:
    """そのモデルが順番待ちを抱えているか。{slots, busy, waiting}。待ちが無ければ None。

    ローカルのランタイムは ControlDeck の中継の使用中の数（live_stats）、ノードのモデルは中継の使用中（slots_busy）で見る。"""
    from app.models_mgmt import live_stats, local_llm, nodes, parallel_slots

    value = str(model or "").removeprefix("controldeck/")
    try:
        item = local_llm.find(value) if value else None
        if item is not None:
            port = int(item.get("port") or 0)
            slots = parallel_slots.slots_of(item)
            busy = int(live_stats.snapshot(port)["busy"]) if port else 0
        else:
            serving = nodes.nodes_serving(value) if value else []
            if not serving:
                return None
            slots = sum(nodes.slots_total(n) for n in serving)
            busy = sum(nodes.slots_busy(n) for n in serving)
    except Exception:  # noqa: BLE001 - 見えなければ出さない
        return None
    waiting = busy - slots
    if waiting <= 0:
        return None
    return {"slots": slots, "busy": busy, "waiting": waiting}
