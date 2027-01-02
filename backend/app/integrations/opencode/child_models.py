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
役割ごとの指定（roles）があればそれが先。ここで決めるのは、指定の無い子（最終検証＝reviewer・評価）だけ。
守り（判定は caller_tier の 1 か所。ここでは書かない）: 秘密の会話・守る条件のある作業（local_only）は、区分が local（この PC と
手元と確認できたノード）のモデルだけ。外部（RunPod・cloud:・OpenCode Go/Zen・手元と確認できない機械）は候補から外し、指定されていても
親のモデルへ戻して理由を出す。鍵の無い会話では全ての行き先を選べる。守る資料は、OpenCode からの ControlDeck の道具
（agent_mcp）が呼び手を常に cloud（外部）として関所へ渡すので、子のモデルがどこでも出ない。
自動は費用のかかる行き先（RunPod・有料のクラウド・Zen）を勝手に使わない。使うのは利用者が候補に入れたものだけ。既定の候補は手元の無料のもの。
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


def _tier(model: str) -> str:
    """そのモデルの行き先の区分（local / external）。判定は caller_tier の 1 か所。分からないものは external。"""
    from app.models_mgmt import gateway
    from app.security import caller_tier

    name = str(model or "").removeprefix("controldeck/")
    try:
        return caller_tier.EXTERNAL if caller_tier.outside_model(name) else caller_tier.tier_of_target(gateway.base_url(), name)
    except Exception:  # noqa: BLE001 - 判定できないものは守る側
        return caller_tier.EXTERNAL


def choices() -> list[dict]:
    """子のモデルに選べる行き先の全部。{alias, label, kind, machine, tier, cost}。

    kind: local（この PC）/ node（登録ノード）/ runpod / cloud（cloud:）/ zen（OpenCode Go・Zen）。
    cost: free / paid（RunPod・外部のクラウド・Zen は費用か定額の枠を使う）。tier は caller_tier の区分。
    源は役割の選択肢と同じ（local_llm・登録ノード・provider._cloud_models_for_opencode・model_choice.ZEN_MODELS）。"""
    from app.integrations.opencode import model_choice, provider, zen
    from app.models_mgmt import local_llm, nodes, runpod

    out: list[dict] = []
    seen: set[str] = set()

    def add(alias: str, label: str, kind: str, machine: str, cost: str) -> None:
        if alias and alias not in seen:
            seen.add(alias)
            out.append({"alias": alias, "label": label, "kind": kind, "machine": machine, "cost": cost, "tier": _tier(alias)})

    try:
        for item in local_llm.llm_instances():
            add(str(item["alias"]), str(item["alias"]), "local", LOCAL_MACHINE, "free")
    except Exception:  # noqa: BLE001 - 設定が読めなくても画面は開く
        logger.exception("ローカルのモデルの一覧を読めませんでした")
    try:
        for node in nodes.list_nodes():
            if not node.get("enabled", True):
                continue
            paid = runpod.is_runpod_node(node)
            for alias in node.get("models") or []:
                add(str(alias), str(alias), "runpod" if paid else "node", str(node.get("name") or node.get("id") or ""),
                    "paid" if paid else "free")
    except Exception:  # noqa: BLE001
        logger.exception("ノードのモデルの一覧を読めませんでした")
    for item in provider._cloud_models_for_opencode():
        add(str(item["id"]), str(item.get("name") or item["id"]), "cloud", str(item.get("provider") or "外部"), "paid")
    if zen.configured():
        for alias, (label, _) in model_choice.ZEN_MODELS.items():
            add(alias, label, "zen", "OpenCode Go/Zen", "paid")
    return out


def node_model_choices() -> list[dict]:
    """（互換）登録ノードのモデルだけ。"""
    return [{"alias": c["alias"], "node_id": "", "machine": c["machine"], "hand": c["tier"] == "local"}
            for c in choices() if c["kind"] in ("node", "runpod")]


def machine_of(model: str) -> str:
    """そのモデルが動く機械の名前（ノードだけが持つモデルはノード名、それ以外はこの PC）。"""
    from app.models_mgmt import nodes

    value = str(model or "").removeprefix("controldeck/")
    if value.startswith("cloud:"):
        return "外部のクラウド"
    if value.startswith(("opencode-go/", "opencode/")):
        return "OpenCode Go/Zen"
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

    if str(model or "").startswith(("cloud:", "opencode-go/", "opencode/")):
        return parallel_slots.EXTERNAL_DEFAULT      # 外部の API はスロットを持たない（従来の本数）
    return parallel_slots.helper_slots(slots_for(model))


def usable_now(model: str) -> bool:
    """そのモデルを今使えるか。ノードだけが持つモデルは、持つノードのどれかが使える状態のとき。ローカルは常に可。"""
    from app.models_mgmt import nodes

    value = str(model or "").removeprefix("controldeck/")
    if not value or value == "auto" or _is_local_instance(value):
        return True
    if value.startswith("cloud:"):
        from app.integrations.opencode import provider

        return provider._cloud_usable(value)
    if value.startswith(("opencode-go/", "opencode/")):
        from app.integrations.opencode import zen

        return zen.configured()
    try:
        serving = nodes.nodes_serving(value)
        if not serving:
            return False
        return any(nodes.view(n)["status"] in _USABLE_STATUS for n in serving)
    except Exception:  # noqa: BLE001 - 状態が読めないときは使えるとみなす（親へ戻して止めない）
        return True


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

    from app.security import caller_tier

    def allowed(model: str) -> bool:
        return bool(model) and (not confidential or _tier(model) == caller_tier.LOCAL)

    locked = "秘密の会話（または守る条件のある作業）では手元のモデルだけを使うため、"

    if mode == "model":
        target = str(settings.get("child_model") or "").strip()
        if not allowed(target):
            return {**base, "fallback": bool(target), "locked": bool(target),
                    "reason": f"{locked}外部の {target} は使わず、親のモデルへ戻しました" if target else ""}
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
        # 既定の候補は手元の無料のものだけ。費用のかかる行き先は、利用者が候補に入れたときだけ使う
        names = [c["alias"] for c in choices() if c["kind"] == "node" and c["tier"] == caller_tier.LOCAL]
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
    for role in ("final_check", "evaluate"):
        if role not in explicit:
            out[role] = model
    return out


def _outside(model: str) -> bool:
    return model.startswith(("cloud:", "opencode-go/", "opencode/"))


def _own_place(model: str) -> bool:
    """「子エージェント」だけの割り当て（設定 › AI を動かす場所）が、このモデルの子に当たるか。無ければ（OpenCode に従う）、子は親と同じに扱う。"""
    from app.models_mgmt import usage_placement

    return bool(model) and not _outside(model) and usage_placement.resolve("subagent")["from"] == "subagent"


def _sent(model: str, since: float | None):
    """since からの間に、子の依頼を実際に送った所（node_router.Outlook）。記録が無ければ None。"""
    from app.models_mgmt import node_router, nodes

    seen = node_router.answered("subagent", model, since) if since else None
    if not seen or not seen[1]:
        return None
    node = None if seen[0] == nodes.LOCAL_ID else nodes.get(seen[0])
    return node_router.Outlook(node, seen[1]) if node is not None or seen[0] == nodes.LOCAL_ID else None


def _seat(model: str, since: float | None = None):
    """子が動く所。送った記録があれば、それ。無ければ、いま起こすと動く所。"""
    from app.models_mgmt import node_router

    return _sent(model, since) or node_router.look(model, "subagent")


def _beside(seat: Any, parent: str) -> tuple[bool, bool]:
    """(親が子と同じ枠で動く見込みか, 同じ枠へ来るかもしれないか)。混み具合で答えが変わらないよう、設定と機械の生き死にだけで決める:
    「自動」の親はこの機械にいると見て（node_router.destination）、空いている機械へ回る分（auto_spread）は「来るかもしれない」に数える。"""
    from app.models_mgmt import auto_spread, local_llm, node_router, nodes

    if not parent or _outside(parent):
        return False, False
    home = node_router.destination(parent, "opencode")
    if seat.node is None:
        named = None if parent == "auto" else local_llm.find(parent)
        same = home is None and (named is None or str(named.get("alias") or parent) == seat.model)          # どのモデルか決まらない親は、同じ枠と見る
        return same, same
    same = home is not None and home[0]["id"] == seat.node["id"]
    return same, same or nodes.is_hand(seat.node) and auto_spread.may_spread(parent, "opencode")


def _room(model: str, parent: str) -> tuple[str, int]:
    """このモデルの子の (枠の名前, 同時に動かしてよい数)。子の割り当てがあれば、行き先の枠（別の機械は、モデルが違っても機械ごとに 1 つ）。"""
    from app.models_mgmt import nodes, parallel_slots

    if not _own_place(model):
        return model, shared_limit(model)
    seat = _seat(model)
    if seat.how == "refuse":          # いまは動く所が無い。1 本ずつ
        return model, 1
    slots = nodes.slots_total(seat.node) if seat.node is not None else slots_for(seat.model)
    name = f"機械 {seat.node.get('name') or seat.node['id']}" if seat.node is not None else seat.model or model
    return name, parallel_slots.helper_slots(slots) if _beside(seat, parent)[1] else min(parallel_slots.MAX_HELPERS, slots)          # 会話の親に 1 つ残すのは、同じ枠を使いうるときだけ


def contends(parent_model: str) -> bool:
    """親と同じモデルの子を、起こさずに親が自分でするか（親と同じ、同時 1 の枠で動く・子の行き先がいま断る）。"""
    from app.models_mgmt import nodes, parallel_slots

    parent = str(parent_model or "").removeprefix("controldeck/")
    if not _own_place(parent):
        return shared_limit(parent) <= 1
    seat = _seat(parent)
    if seat.how == "refuse":
        return True
    slots = nodes.slots_total(seat.node) if seat.node is not None else slots_for(seat.model)
    return _beside(seat, parent)[0] and parallel_slots.helper_slots(slots) <= 1


def place_mark() -> str:
    """子の割り当ての印。変わったら、使っていない会話のサーバーを作り直す（レビューを子で起こすかなどは、起こすときの設定で決まる）。"""
    from app.models_mgmt import usage_placement

    own = usage_placement.resolve("subagent")
    return f"子 {[(c['node'], c['model']) for c in own['chain']]} {own['last']}" if own["from"] == "subagent" else "子"


def limits_for(agent_models: dict[str, str], parent_model: str) -> dict[str, Any]:
    """権限プラグインへ渡す形: {agents: {名前: モデル}, limits: {モデル: 同時の上限}}。モデルが空の子は親のモデル。
    「子エージェント」の割り当てがあれば、モデルの代わりに行き先の枠（_room。同じ機械へ行く子は 1 つの枠に数える）。"""
    parent = str(parent_model or "").removeprefix("controldeck/")
    agents = {name: (str(model or "").removeprefix("controldeck/") or parent) for name, model in agent_models.items()}
    rooms = {model: _room(model, parent) for model in sorted(set(agents.values()))}
    return {"agents": {name: rooms[model][0] for name, model in agents.items()}, "limits": dict(rooms.values())}


def waiting_state(model: str, since: float | None = None) -> dict | None:
    """そのモデルが順番待ちを抱えているか。{slots, busy, waiting}。待ちが無ければ None。
    「子エージェント」の割り当てがあれば、子が動く機械・モデルの枠で見る（since = 子の始まり）。

    ローカルのランタイムは ControlDeck の中継の使用中の数（live_stats）、ノードのモデルは中継の使用中（slots_busy）で見る。"""
    from app.models_mgmt import live_stats, local_llm, node_router, nodes, parallel_slots

    value = str(model or "").removeprefix("controldeck/")
    try:
        far = None
        if _own_place(value):
            seat = _seat(value, since)
            far, value = seat.node, "" if seat.how == "refuse" else seat.model
        item = local_llm.find(value) if value and far is None else None
        if far is not None:
            slots, busy = nodes.slots_total(far), node_router.crowd(far)
        elif item is not None:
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


REFUSED = "いまは動かせません。"          # 断られている間だけカードに出す文の頭


def _place_info(model: str, seat: Any) -> dict:
    """行き先を、カードの {machine, external, ran} に。ran は、割り当てが別のモデルへ替えたときだけ（無ければ空）。"""
    from app.models_mgmt import nodes

    far = seat.node if seat.node is not None and not nodes.on_this_machine(seat.node) else None
    return {"machine": str(far.get("name") or far["id"]) if far else LOCAL_MACHINE, "external": far is not None and not nodes.is_hand(far), "ran": seat.model if seat.model != model else ""}


def settle_card(tool: dict, *, over: bool = False) -> bool:
    """子のカードの機械・外部の印・モデルを、実際に送った記録に合わせる（起こした時の見込みのままにしない）。動いた・終わった（over）子に「いまは動かせません」を残さない。
    変えたら True。割り当てが無い・外部のモデル・記録が無いときは、機械を変えない。"""
    from app.models_mgmt import usage_placement

    value = str(tool.get("model") or "").removeprefix("controldeck/")
    seat = _sent(value, tool.get("started_at")) if value and not _outside(value) and usage_placement.wants_nodes("subagent") else None
    now = {**(_place_info(value, seat) if seat else {}), **({"note": ""} if (seat or over) and str(tool.get("note") or "").startswith(REFUSED) else {})}
    changed = {key: new for key, new in now.items() if (tool.get(key) or "") != (new or "")}
    tool.update({key: new or None for key, new in changed.items()})          # 消えた印も空の値で書く（保存と画面は行を上書きで混ぜるので、項目を消すだけでは前の文が残る）
    return bool(changed)


def card_info(model: str, parent_model: str, since: float | None = None) -> dict:
    """子のカードに出す、機械・外部の印・親へ戻した理由。{machine, external, note}。割り当てが別のモデルへ替えるときは、その名前 ran も。
    動く所が決まっていなければ machine は空で、note に理由。since = 子の始まり（動き始めた子は、実際に送った機械）。"""
    from app.integrations.opencode import provider
    from app.models_mgmt import usage_placement
    from app.security import caller_tier

    value = str(model or "").removeprefix("controldeck/")
    info = {"machine": machine_of(value), "external": _tier(value) != caller_tier.LOCAL, "note": ""}
    try:
        decision = plan(provider.get_settings(), parent_model, confidential=provider._confidential())
        if decision.get("fallback"):
            info["note"] = decision["reason"]
        if not _outside(value) and usage_placement.wants_nodes("subagent"):
            seat = _seat(value, since)
            info.update({key: new for key, new in _place_info(value, seat).items() if new or key != "ran"})
            if seat.how == "refuse":          # どこで動くか決まっていない（ホーム・早見表と同じ）。この PC とは言わない
                info.update(machine="", note=REFUSED + seat.detail)
    except Exception:  # noqa: BLE001 - 表示だけ
        pass
    return info
