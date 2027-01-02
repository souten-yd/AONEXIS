"""「自動」の依頼を、空いている手元の機械へも分ける（docs/distributed-work.md。2026-12-28 利用者「自動で分散する方法と、手動で設定できる方法を持って」）。

用途の割り当ても名指しも無い依頼だけが対象。この機械のモデルが読み込み済みで空いていれば、この機械で動かす。埋まっているか、まだ読み込んでいなければ、
起きている手元の機械の、読み込み済みで空いているモデルへ回す（寝ている機械は起こさない。外の機械・依頼が収まらないモデルへは回さない）。
同じ会話や同じ作業の続きは、前と同じ機械へ送る（読み込んだ文脈を使い回すため）。並べて動く子エージェントは、枠の数だけ別々の機械へ分かれる。

人が頼んだ重い仕事（HEAVY。調査・OpenCode・子エージェント・Nexarch・人が始めたワークフロー）で、この機械では足りない（枠が埋まっている・依頼が収まらない）ときは、
起きている機械のまだ読み込んでいないモデルも使い、休んでいる手元の機械を裏で起こす（起こしてよいかは placement/wake.py の表）。起きるのは待たず、この機械で進める。
起きた後の依頼から、その機械の空きを使う。会話と背景の仕事では起こさない。
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import OrderedDict
from typing import Any

from app.models_mgmt import node_router, nodes, swap_scheduler
from app.models_mgmt.node_router import Candidate

THREADS, THREAD_SECONDS = 500, 30 * 60
ANSWER_TOKENS = 4096                    # 依頼が上限を言わないときに、返事のために空けておく長さ
HEAVY = frozenset({"research", "opencode", "subagent", "nexarch", "workflow"})          # 眠っている機械を起こしてでも分ける用途（人が頼んだときだけ）

_threads: OrderedDict[str, tuple[float, str]] = OrderedDict()          # 続きの印 → (時刻, 機械)
_lock = threading.Lock()


def enabled() -> bool:
    from app.placement import store

    return store.get("llm").spread != "one"


def _thread(payload: dict) -> str:
    """会話や作業の続きの印: 初めの指示と最初の利用者の文（続きの依頼でも変わらない）。"""
    messages = [m for m in payload.get("messages") or [] if isinstance(m, dict)]
    first = next((n for n, m in enumerate(messages) if m.get("role") == "user"), len(messages) - 1)
    head = json.dumps(messages[:first + 1], ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(head.encode("utf-8", "replace")).hexdigest() if messages else ""


def _was(thread: str) -> str:
    with _lock:
        at, machine = _threads.get(thread, (0.0, ""))
        return machine if time.monotonic() - at < THREAD_SECONDS else ""


def _free(cand: Candidate) -> int:
    """空き枠。行き先を決めたばかりで、まだ使用中の数に入っていない依頼の分も引く。"""
    return cand.free - swap_scheduler.expected(cand.id)


def _remember(thread: str, machine: str) -> None:
    if not thread:
        return
    with _lock:
        _threads[thread] = (time.monotonic(), machine)
        _threads.move_to_end(thread)
        while len(_threads) > THREADS:
            _threads.popitem(last=False)


def _room(payload: dict) -> int:
    """この依頼が収まるのに要る文脈の長さの見込み（多めに見る）。"""
    from app.workflows import chat_compaction

    asked = payload.get("max_completion_tokens") or payload.get("max_tokens")
    tools = len(json.dumps(payload.get("tools") or [], ensure_ascii=False, default=str)) // 3
    said = sum(chat_compaction.estimate_tokens(m) for m in payload.get("messages") or [] if isinstance(m, dict))
    return int(1.3 * (said + tools)) + (asked if isinstance(asked, int) and asked > 0 else ANSWER_TOKENS)


def _here(payload: dict, plan: list[Candidate] | None) -> Candidate | None:
    """この機械で動く見込みの候補。この機械で動くと決まっていなければ None。"""
    from app.models_mgmt import gateway

    if plan is None:
        instance = gateway.resolve_instance(str(payload.get("model") or ""))
        return node_router._local_candidate(str(instance["alias"]))  # noqa: SLF001
    if plan and all(c.node is not None and nodes.on_this_machine(c.node) for c in plan):          # この機械の中の、別の実行環境
        return plan[0]
    return None


def _fits(payload: dict, node: dict, model: str) -> bool:
    fact = nodes.fact_of(node, model)
    if int(fact.get("ctx") or 0) < _room(payload):
        return False
    return not (payload.get("tools") and not fact.get("tools") or node_router._has_images(payload) and not fact.get("vision"))  # noqa: SLF001


def _may_take(node: dict) -> bool:
    """「自動」の依頼を回してよい、手元のほかの機械か（いま使えるかは見ない）。"""
    return not node.get("provider") and nodes.is_hand(node) and not nodes.on_this_machine(node)


def _elsewhere(payload: dict, *, unloaded: bool = False) -> list[Candidate]:
    """回してよい、手元の機械のモデル（1 台に 1 つ）。読み込み済みで、空いていて速い順。unloaded なら、まだ読み込んでいないモデルも（読み込み済みの後ろ）。"""
    found = []
    for node in nodes.list_nodes():
        if not _may_take(node) or not nodes.is_available(node):
            continue
        fitting = [model for model in node.get("models") or [] if _fits(payload, node, model)]
        for model in sorted(fitting, key=lambda name: not nodes.has_loaded(node, name)):
            cand = node_router._remote_candidate(node, model)  # noqa: SLF001
            if (not cand.loaded and not unloaded) or _free(cand) <= 0 or cand.switching:
                continue
            cand.model, cand.spare = model, True
            found.append(cand)
            break
    return sorted(found, key=lambda c: (not c.loaded, -_free(c), c.latency_ms))


def elsewhere(payload: dict, *, unloaded: bool) -> list[Candidate]:
    """選んだ機械もこの機械も使えない依頼を、代わりに受けられる手元の機械（node_router.stand_in が使う）。読み込み済みで空きのある物。
    unloaded なら、まだ読み込んでいないモデルも後ろに足す（ほかに道が無いときだけ）。"""
    return _elsewhere(payload, unloaded=unloaded)


def _heavy(usage: str) -> bool:
    return usage in HEAVY and not node_router.is_background()


def _short(payload: dict, local: Candidate) -> bool:
    """この機械では足りないか: 枠が埋まっている、または依頼がこの機械のモデルに収まらない。"""
    return _free(local) <= 0 or local.node is None and _outgrown(payload)


def _outgrown(payload: dict) -> bool:
    """依頼が、この機械のモデルに収まらないか。"""
    from app.models_mgmt import compaction, gateway

    try:
        window = compaction.window_of(gateway.resolve_instance("auto"))
    except Exception:  # noqa: BLE001 - 分からなければ、足りているとみなす（起こさない側）
        return False
    return 0 < window < _room(payload)


def _need(payload: dict) -> str:
    """ゲームをする機械が要る訳。依頼の収まるモデルが、起きている機械に無いときだけ（枠が埋まっているだけでは、待つより早いと言えないので起こさない）。"""
    if not _outgrown(payload) or any(_may_take(node) and nodes.is_available(node) and any(_fits(payload, node, model) for model in node.get("models") or []) for node in nodes.list_nodes()):
        return ""
    return "この長さの頼みが収まるモデルが、起きている機械にありません"


def _asleep(payload: dict) -> dict | None:
    """起こせば使える、休んでいる手元の機械（起こしてよいかの表が許すか、聞けばよい機械で、依頼の収まるモデルを持つ）。起こしてよい機械が先で、
    ゲームをする機械は、ほかに起こす・聞く機械が無いときだけ。"""
    from app.placement import wake

    asleep = [node for node in nodes.list_nodes()
              if node.get("enabled", True) and not node.get("provider") and nodes.is_hand(node) and not nodes.on_this_machine(node)
              and not nodes.is_available(node) and not nodes.state(node["id"]).busy and nodes.is_wakeable(node)
              and any(_fits(payload, node, model) for model in node.get("models") or [])]
    need = _need(payload) if any(nodes.games(node) is not False for node in asleep) else ""
    answers = [(node, answer) for node in asleep if (answer := wake.ask(node, wake.PERSON, wake.HEAVY, need=need)).ok or answer.code == "ask"]
    return min(answers, key=lambda row: (nodes.games(row[0]) is not False, not row[1].ok), default=(None, None))[0]


def _open(asked: str, usage: str) -> bool:
    """分けてよい依頼か: 名指しでなく、用途の割り当ても無く、「1 台で」でもない。"""
    from app.models_mgmt import usage_placement

    if asked not in ("", "auto") or not nodes.list_nodes() or not enabled():
        return False
    placed = usage_placement.resolve(usage or "other")
    return not placed["chain"] and placed["last"] == "auto"


def may_spread(model: str, usage: str) -> bool:
    """混めば、手元の別の機械へ回りうる頼みか（設定だけで決まる。いまの混み具合は見ない）。"""
    return _open(model, usage)


def helpers(model: str, usage: str) -> list[tuple[dict, str | None]]:
    """「自動」の仕事を、この機械が埋まっている・まだ読み込んでいないときに受ける手元の機械 (機械, そこでのモデル)。見るだけ。
    いま受けられない機械（寝ている・ゲーム中・読み込み済みの空きが無い）は、モデルを None にして後ろへ並べる。"""
    if not _open(model, usage):
        return []
    able = [(cand.node, cand.model) for cand in _elsewhere({"messages": []}, unloaded=_heavy(usage)) if cand.node is not None]
    known = {node["id"] for node, _ in able}
    return [*able, *((node, None) for node in nodes.list_nodes() if node["id"] not in known and node.get("enabled", True) and node.get("models") and _may_take(node))]


def spare(model: str, usage: str) -> int:
    """「自動」の仕事を並べるとき、この機械のほかに使える空き枠の数（調査の観点ごとの要約など、同時に流す本数を決めるため）。"""
    return sum(max(0, _free(cand)) for cand in _elsewhere({"messages": []})) if _open(model, usage) else 0


def _choose(payload: dict, plan: list[Candidate] | None, *, asked: str, usage: str) -> tuple[Candidate, list[Candidate], Candidate | None] | None:
    """(この機械の候補, 回してよい機械, 回す先。この機械で動かすなら None)。分ける話でなければ None。何も覚えず、何も数えない。"""
    from fastapi import HTTPException

    if not _open(asked, usage):
        return None
    try:
        local = _here(payload, plan)
    except HTTPException:
        return None
    if local is None:
        return None
    short = _heavy(usage) and _short(payload, local)
    others, before = _elsewhere(payload, unloaded=short), _was(_thread(payload))
    chosen = next((c for c in others if c.id == before), None)
    if chosen is None and others and (short or not (local.loaded and _free(local) > 0)):
        chosen = others[0]
    return local, others, chosen


def widen(payload: dict, plan: list[Candidate] | None, *, asked: str, usage: str) -> list[Candidate] | None:
    """これから送る依頼について、振り分けの結果が「この機械」だった自動の依頼を、必要なら手元の別の機械へ。変えないときは plan のまま返す。"""
    found = _choose(payload, plan, asked=asked, usage=usage)
    if found is None:
        return plan
    place = found[2].id if found[2] else nodes.LOCAL_ID
    _remember(_thread(payload), place)
    swap_scheduler.expect(place)
    node_router.note_answer(usage, asked, place, found[2].model if found[2] else "")          # 読み込みや長い文の下読みの間も、ホームが行き先を描けるように（答え始めたら、ゲートウェイが書き直す）
    return _queue(plan, found)


def spread(payload: dict, plan: list[Candidate] | None, *, asked: str, usage: str) -> list[Candidate] | None:
    """widen と同じ答え。見るだけで、行き先を覚えない・使用中に数えない（node_router.look が使う）。"""
    found = _choose(payload, plan, asked=asked, usage=usage)
    return plan if found is None else _queue(plan, found)


def _queue(plan: list[Candidate] | None, found: tuple[Candidate, list[Candidate], Candidate | None]) -> list[Candidate] | None:
    local, others, chosen = found
    if chosen is None:
        return plan
    back = plan or [Candidate(nodes.LOCAL_ID, None, local.loaded, local.free, 0.0, False, local.switch_cost_ms, True)]
    return [chosen, *(c for c in others if c is not chosen), *back]


def _help(payload: dict, found: tuple | None, usage: str) -> dict | None:
    """人が頼んだ重い仕事で、この機械では足りず、起きている機械にも空きが無いとき、起こす機械。found は _choose の答え。"""
    if found is None or found[2] is not None or not _heavy(usage) or not _short(payload, found[0]):
        return None
    return _asleep(payload)


async def reach(payload: dict, plan: list[Candidate] | None, *, asked: str, usage: str) -> list[Candidate] | None:
    """widen に、眠っている機械を裏で起こすことを足した入口（ゲートウェイが呼ぶ）。起きるのは待たない。"""
    import asyncio

    from app.models_mgmt import node_wake
    from app.placement import wake

    node = await asyncio.to_thread(lambda: _help(payload, _choose(payload, plan, asked=asked, usage=usage), usage))
    answer = await asyncio.to_thread(lambda: wake.ask(node, wake.PERSON, wake.HEAVY, need=_need(payload))) if node is not None and not node_wake.is_waking(node["id"]) else None
    if answer is not None and answer.ask:
        node_router._note_ask(node, answer.text)  # noqa: SLF001 - 聞くだけで、この依頼はこの機械で進める
    elif answer is not None and answer.ok:
        node_wake.start(node, **({"why": answer.need} if answer.need else {}))
        node_router._record(model=asked or "auto", usage=usage, chosen=None, skipped=f"{answer.need or 'この機械では足りない'}ので、{node['id']} を裏で起こします")  # noqa: SLF001
    return await asyncio.to_thread(widen, payload, plan, asked=asked, usage=usage)


def crowded(model: str, usage: str) -> bool:
    """内部の生成（この機械のモデルを直に呼ぶ）を、ゲートウェイの振り分けへ回すべきか: 自動の依頼で、この機械が埋まっているか、まだ読み込んでいない。
    人が頼んだ重い仕事で、眠っている機械を起こせるときも（起こすのは入口の reach）。見るだけ（待ちの表示や「手元のモデルか」の確かめからも呼ばれる）。"""
    payload = {"model": model, "messages": []}
    found = _choose(payload, None, asked=model, usage=usage)
    return found is not None and (found[2] is not None or _help(payload, found, usage) is not None)


def stays(model: str, usage: str) -> None:
    """自動の依頼を、これからこの機械のモデルへ直に送る。使用中の数に入るまでの間、行き先に数える（同時に来た依頼が固まらないように）。"""
    if _open(model, usage):
        swap_scheduler.expect(nodes.LOCAL_ID)


def reset() -> None:
    with _lock:
        _threads.clear()
    swap_scheduler.forget_expected()
