"""ゲートウェイの振り分け: モデル名と用途から、この機械か登録したノードかを選び、ノードへは中継する。

選ぶ順（models_mgmt/nodes.py の状態を読む）:
 ① そのモデルが載っている（登録のモデル一覧）② 健康（外されていない・busy でない。守る資料は手元のノードだけ）
 ③ 用途（チャットは「チャットの主のノード」を優先。重い一括は空いているノードへ。主の最後の 1 枠は会話に残す）
 ④ モデルを**読み込み済み**のノードを最優先（置いてあるだけのノードは、読み込み済みが無い・全部埋まっているときだけ。
    切り替えの費用 switch_cost を遅延に足して比べる。busy_switching は避ける）⑤ 空き枠 ⑥ 同じモデルが続く依頼は同じノードへ寄せる ⑦ 遅延（EMA）
失敗は**ストリームの開始前だけ**次の候補へ回す。クライアントへ送り始めた後に切れたら再送せず、「中断」を返して終える。
busy（ゲーム中）の応答・中断を受けたら、健康確認の 30 秒を待たずに即座にそのノードを外す。

この機械（local）は候補の 1 つ。ただしモデルが「この PC では動かさない」（node_only）なら候補に入れない。ノードが全部使えない・
枠が埋まったまま待ち切れないときは 503 + Retry-After（あとで再試行）を返す。名指しのモデルを持つ機械が使えない（落ちている・起きない・ゲーム中）ときだけは、
設定（仕事の配り方の unavailable。既定は here）に従って、この機械の既定のモデルが代わりに答える（`will_stand`・`stand_in`。黙って替えず、来歴と見出しに残す）。
先頭が local なら従来の経路（Host の起動・受け入れ制御・載せ替えの調停）へそのまま渡す
（この機械の「呼ばれたらロードする」動きは変えない）。守る資料の仕事で手元の候補が全部落ちていたら、クラウドへ逃がさず失敗させる。
"""
from __future__ import annotations

import asyncio
import contextvars
import hmac
import json
import logging
import re
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, AsyncIterator

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

from app.models_mgmt import node_cache, node_only, node_words, nodes, swap_scheduler
from app.placement import asks, prefs, wake

logger = logging.getLogger("control_deck.models.node_router")
_audit_log = logging.getLogger("control_deck.audit")

INTENT_HEADER = "x-llm-intent"
NODE_ONLY_WAIT_S = 120.0                 # node_only のモデルで、ノードの枠が空くまで待つ上限（超えたら 503 + Retry-After）
NODE_ONLY_POLL_S = 0.25
LOCAL_SWITCH_COST_MS = 30000.0           # この機械で未ロードのモデルを起こす費用の見積り（既存の「呼ばれたらロード」）
DEFAULT_SWITCH_COST_MS = 30000.0
_ABORT_RE = re.compile(rb'"(?:code|type)"\s*:\s*"(node_busy|node_aborted)"')
_decisions: deque[dict] = deque(maxlen=100)
_last_node: dict[str, str] = {}          # モデル → 直近に成功したノード（同じモデルが続く依頼を寄せる）


class _Retry(Exception):
    """この候補は使えなかった（まだ何もクライアントへ送っていない）。次の候補へ回す。"""


@dataclass
class Candidate:
    id: str
    node: dict | None        # None = この機械
    loaded: bool
    free: int
    latency_ms: float
    switching: bool
    switch_cost_ms: float
    hand: bool
    model: str = ""          # 用途の割り当てが決めたモデル（そのノードでの名前）。空なら依頼のモデルのまま
    wait: bool = False       # 枠が埋まっていたら空くまで待つ（用途が「その機械だけ」のとき）
    spare: bool = False      # 空いていれば使うだけの機械（auto_spread）。だめなら起こさずに次へ


def intent_of(request: Request) -> str:
    """chat（会話）か batch（DeepResearch・取り出し・Noesis の仕事などの重い一括）。X-LLM-Intent が優先、無ければ背景の印で batch。"""
    value = (request.headers.get(INTENT_HEADER) or "").strip().lower()
    if value in ("chat", "batch"):
        return value
    from app.models_mgmt import gateway

    return "batch" if gateway._is_background(request) else "chat"  # noqa: SLF001


def _local_candidate(model: str) -> Candidate | None:
    from app.models_mgmt import local_llm, parallel_slots

    instance = local_llm.find(model)
    if instance is None:
        return None
    slots = parallel_slots.slots_of(instance)
    busy = nodes._local_busy([instance])  # noqa: SLF001
    loaded = bool(instance.get("loaded"))
    return Candidate(nodes.LOCAL_ID, None, loaded, max(0, slots - busy), 0.0, False,
                     0.0 if loaded else LOCAL_SWITCH_COST_MS, True)


def _remote_candidate(node: dict, model: str) -> Candidate:
    st = nodes.state(node["id"])
    free = nodes.slots_total(node) - nodes.slots_busy(node)
    cost = st.switch_cost_ms or DEFAULT_SWITCH_COST_MS
    loaded = nodes.has_loaded(node, model)
    return Candidate(node["id"], node, loaded, max(0, free), st.stat.ema or 0.0, st.switching,
                     0.0 if loaded else cost, nodes.is_hand(node))


def _remote_role_candidate(node: dict) -> Candidate:
    st = nodes.state(node["id"])
    free = nodes.slots_total(node) - nodes.slots_busy(node)
    return Candidate(node["id"], node, True, max(1, free), st.stat.ema or 0.0, st.switching, 0.0, nodes.is_hand(node))


def order(cands: list[Candidate], *, model: str, intent: str, chat_main: str) -> list[Candidate]:
    """候補の並べ替え（上の docstring の順）。"""
    loaded_free = any(c.loaded and c.free > 0 for c in cands)
    last = _last_node.get(model, "")

    def key(c: Candidate) -> tuple:
        if intent == "chat":
            intent_rank = 0 if (not chat_main or c.id == chat_main) else 1
        else:        # batch: 主のノードは最後の 1 枠を会話に残す
            intent_rank = 1 if (chat_main and c.id == chat_main and c.free <= 1) else 0
        tier = 0 if c.loaded else (1 if loaded_free else 0)
        return (c.switching, intent_rank, tier, c.free <= 0, 0 if c.id == last else 1, c.latency_ms + c.switch_cost_ms)

    return _spare_this_machine(sorted(cands, key=key))


def _spare_this_machine(ordered: list[Candidate]) -> list[Candidate]:
    """この機械のメモリが足りない間（注意・危険）は、まだ載せていない手元を、ほかの機械の後ろへ回す。載っている手元と、ほかに候補が無いときは変えない。"""
    from app.resources import pressure

    if not pressure.holds_background():
        return ordered
    mine = [c for c in ordered if c.node is None and not c.loaded]
    others = [c for c in ordered if not (c.node is None and not c.loaded)]
    return others + mine if mine and others else ordered


_looking: contextvars.ContextVar[bool] = contextvars.ContextVar("node_router_looking", default=False)          # 見るだけ（look）の間。記録も監査も残さない


def _record(**fields: Any) -> None:
    if _looking.get():
        return
    _decisions.append({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), **fields})


_background: contextvars.ContextVar[bool] = contextvars.ContextVar("node_router_background", default=False)
_booked: contextvars.ContextVar[bool] = contextvars.ContextVar("node_router_booked", default=False)          # いま受けている依頼は、予約の中の OpenCode の物
_unmet: contextvars.ContextVar[tuple[dict, wake.Answer] | None] = contextvars.ContextVar("node_router_unmet", default=None)      # 起こせば使えたのに、起こさなかった (機械, 起こしてよいかの答え)
BACKGROUND_USAGES = frozenset({"noesis", "news"})       # 人が待っていない仕事の用途（自動の更新・索引・ニュース）


def mark_background(request: Request | None, usage: str = "") -> bool:
    """この依頼が、人の待っていない背景の仕事か（X-LLM-Priority: background か、背景の用途）と、予約の中の OpenCode の物かを覚える。背景の仕事は、眠っている機械を起こさない。"""
    from app.models_mgmt import gateway

    booked = _booking(request)
    quiet = usage in BACKGROUND_USAGES or (request is not None and gateway._is_background(request)) or booked is False  # noqa: SLF001
    _background.set(quiet)
    _booked.set(booked is True)
    return quiet


BOOKED_HEADER = "X-Control-Deck-Booked"          # 内部の依頼の見出し: 予約の中で始めた OpenCode の物（署名つき）


def booked_header(run: str) -> dict[str, str]:
    """予約の中で始める OpenCode が、AI への頼みに付ける見出し（run は実行の id）。人が待っている所で始める物なら空。予約は「起こさない」でも止まらないので、署名して、外の呼び手が名乗れないようにする。
    鍵は Add-on の鍵と同じ（data に残る）なので、本体を起動し直した後も、動き続けている OpenCode の印は期限まで生きる。"""
    from app.addons import tokens

    if not _background.get():
        return {}
    return {BOOKED_HEADER: tokens.issue("control-deck", subject=run, kind="booked", unattended=True, ttl_seconds=tokens.BOOKED_TOKEN_TTL_SECONDS)}


def _booking(request: Request | None) -> bool | None:
    """予約の印の付いた依頼か。無い（か、この機械が出した印ではない）なら None。期限を過ぎていれば False で、人の待っていない仕事として扱う（何も起こさない）。"""
    mark = str((getattr(request, "headers", None) or {}).get(BOOKED_HEADER) or "")
    if not mark:
        return None
    from app.addons import tokens

    try:
        claims = tokens.verify(mark, addon_id="control-deck", kind="booked", max_ttl_seconds=tokens.BOOKED_TOKEN_TTL_SECONDS, allow_expired=True)
    except tokens.AddonTokenError:
        return None
    if claims["exp"] > time.time():
        return True
    logger.info("予約の印の期限が過ぎているので、機械を起こしません run=%s", claims.get("sub"))
    return False


class MachineDown(HTTPException):
    """選んだモデルの機械が、落ちている・寝ている・切れた・ゲーム中で使えない失敗。代わりに答えてよいのはこれだけ
    （設定の食い違い・枠の満杯・RunPod の上限などの 409/503 は、そのまま返す）。"""


STAND_IN_HEADER = "X-Control-Deck-Stand-In"      # ゲートウェイの応答の見出し: 選んだ機械が使えず、この機械が代わりに答えたときの「機械の id;理由」
TURN_HEADER = "X-Control-Deck-Turn"              # 内部の依頼の見出し: どの会話の回（返事の id）の依頼か。「今すぐ答える」と来歴を、その回にだけ当てる
_TURN_KEY = secrets.token_bytes(32)              # この起動だけの鍵。回の印は、これで署名した物だけを受ける（外から来た見出しは捨てる）
_waiting: dict[str, dict[asyncio.Future, str]] = {}      # 機械 → 起きるのを待っている依頼（→ その回）。「この機械で今すぐ答える」で抜ける
_answers: dict[tuple[str, str], tuple[float, str, str]] = {}          # (用途, 頼まれたモデル) → 最後に送った・答え始めた (時刻, 機械, そこで動くモデル。分からなければ空)。ホームが、動いている作業の機械を描くため
_answers_lock = threading.Lock()
_left: deque[str] = deque(maxlen=200)              # 「今すぐ答える」で待つのをやめた回
_stood: deque[dict] = deque(maxlen=50)             # 代わりに答えた記録（回・用途・答えた機械とモデル）。会話の来歴に 1 行を残すため
_turn: contextvars.ContextVar[str] = contextvars.ContextVar("node_router_turn", default="")
_stands: contextvars.ContextVar[bool] = contextvars.ContextVar("node_router_stands", default=False)       # この依頼は、だめならこの機械で答える
_skipped: contextvars.ContextVar[bool] = contextvars.ContextVar("node_router_skipped", default=False)     # 起きるのを待たずに抜けた
_refused_by: contextvars.ContextVar[str] = contextvars.ContextVar("node_router_refused_by", default="")   # この依頼に 5xx を返した機械（起きてはいる）


def is_background() -> bool:
    return _background.get()


def asker(usage: str) -> tuple[str, str]:
    """この用途の LLM の依頼は、だれの頼みか（placement/wake.py の表の行, 頼んだ Add-on）。決めるのはここだけ（ゲートウェイから来ても、サーバーの中の Add-on 用 AI から来ても同じ）。"""
    kind, _, addon = usage.partition(":")
    if _background.get() or usage in BACKGROUND_USAGES:
        return wake.BACKGROUND, ""
    if kind == "addon":
        return wake.ADDON, addon or kind
    return wake.BOOKED if _booked.get() else wake.PERSON, ""


def work_for() -> str:
    """いまのコマンド・Add-on・チームは、だれの頼みか。人が待っていない所から動くのは、人が決めた予約の物だけ。"""
    return wake.BOOKED if _background.get() else wake.PERSON


def may_wake(node: dict, model: str = "", need: str = "") -> bool:
    """人（予約の中の OpenCode の依頼なら、予約）が頼めば、起こして使う機械か（行き先の見込み・待ちの行・一覧のため。見るだけ）。"""
    return nodes.is_wakeable(node) and wake.ask(node, wake.BOOKED if _booked.get() else wake.PERSON, wake.LLM, model=model, need=need).ok


def _note_ask(node: dict, answer: wake.Answer) -> asks.Ask | None:
    return None if _looking.get() else asks.wake(node, answer, turn=_turn.get())


def _refusal(exc: HTTPException) -> HTTPException:
    """使える機械が無い失敗の、返し方（どこで分かっても同じ）。聞けば起こせた機械があれば、問いを残して 409（needs_ask）。聞けない・「いいえ」と答えたばかりなら、元の失敗に、起こさなかった訳を足す。"""
    if _unmet.get() is None or _stands.get() and isinstance(exc, MachineDown):          # この機械が代わりに答える依頼は、止めない
        return exc
    node, answer = _unmet.get()
    question = _note_ask(node, answer) if answer.ask else None
    if question is not None:
        return HTTPException(status_code=409, detail=asks.detail(f"{node['name']}: {answer.text}。{asks.HOW}", question))
    if not isinstance(exc.detail, str):
        return exc
    return type(exc)(status_code=exc.status_code, detail=f"{exc.detail}。{node['name']}: {node_words.NO_WAKE['declined'] if answer.ask else answer.text}", headers=exc.headers)


def outside_held(model: str, by: str = "gpu", *, quiet: bool = False) -> HTTPException | None:
    """家の外（RunPod・クラウド）へ送ってはいけない訳（「家の外の AI」の設定。送ってよければ None）。聞いてからの決まりなら、台帳に問いを残す。
    人の待っていない仕事は聞けないので、送らない。by は頼んだ道（通しは、同じ道の 1 回だけに効く）。"""
    gate = prefs.outside_gate()
    if not gate or gate == "ask" and not _background.get() and asks.passes(model, by, _turn.get()):
        return None
    if gate == "never":
        return HTTPException(status_code=403, detail="「家の外の AI」を使わない設定です")
    if quiet or _looking.get() or _background.get():
        return HTTPException(status_code=503, detail="家の外の AI は、人に聞いてから使う設定です。この仕事では聞けないので、送りません")
    return HTTPException(status_code=409, detail=asks.detail("家の外の AI へ送る前に聞く設定なので、まだ送っていません。送ってよいと答えてから、もう一度送ってください", asks.outside(model, by, turn=_turn.get())))


def unattended() -> contextvars.Token:
    """この先の LLM の依頼は、人が待っていない（予約・出来事で始まったワークフローなど）。戻すときは token を _background.reset へ。"""
    return _background.set(True)


def attend(someone: bool) -> None:
    """この task の仕事を、人が待っているか。"""
    _background.set(not someone)


def stands_in(usage: str, *, api: bool = False) -> bool:
    """選んだ機械が使えないとき、この機械の既定のモデルで答える決まりか（設定 › まかせ方 › くわしく › 仕事の配り方）。用途の割り当てで「待つ」「断る」を選んだ用途は、そちらに従う。
    api = 名乗らない外からの呼び手。名指しを黙って替えると困る人がいるので、設定で選んだときだけ。"""
    from app.models_mgmt import usage_placement
    from app.placement import store

    mode = store.get("llm").unavailable
    if mode == "refuse" or (api and mode != "here_api"):
        return False
    return usage_placement.resolve(usage or "other")["last"] not in ("wait", "refuse")


def mark_turn(turn: str) -> None:
    """この task（会話の 1 回の仕事）が出す LLM の依頼に、回の印を付ける（gateway.client_headers が見出しにする）。"""
    _turn.set(str(turn or "")[:64])


def _sign(turn: str) -> str:
    return hmac.new(_TURN_KEY, turn.encode("utf-8", "replace"), "sha256").hexdigest()[:32]


def turn_header() -> dict[str, str]:
    """この task の回の印を、内部の依頼に付ける見出し（署名つき）。印が無ければ空。"""
    turn = _turn.get()
    return {TURN_HEADER: f"{turn}.{_sign(turn)}"} if turn else {}


def read_turn(request: Any) -> str:
    """依頼の回の印。この起動の AONEXIS が付けた物（署名が合う物）だけを受け、外の呼び手が書いた見出しは無い物とする。"""
    value = str((getattr(request, "headers", None) or {}).get(TURN_HEADER.lower()) or (getattr(request, "headers", None) or {}).get(TURN_HEADER) or "")
    turn, _, mark = value.rpartition(".")
    return turn if turn and hmac.compare_digest(mark, _sign(turn)) else ""


def note_answer(usage: str, asked: str, machine: str, model: str = "") -> None:
    """この用途・このモデルの依頼に、いま送った・答え始めた機械と、そこで動くモデルを覚える（この起動の間だけ。中身も、だれの依頼かも残さない）。"""
    key = (usage, (asked or "auto")[:200])
    with _answers_lock:          # 振り分けは別のスレッドから、答え始めはイベントループから書く
        _answers.pop(key, None)
        while len(_answers) >= 200:
            _answers.pop(next(iter(_answers)))
        _answers[key] = (time.time(), machine or nodes.LOCAL_ID, model)


def answering(usage: str, asked: str, since: float, until: float | None = None) -> str | None:
    """この用途・このモデルの依頼に、since（〜until）の間に最後に送った・答え始めた機械。その間の記録が無ければ None。"""
    found = answered(usage, asked, since, until)
    return found[0] if found else None


def answered(usage: str, asked: str, since: float, until: float | None = None) -> tuple[str, str] | None:
    """answering と同じ記録の (機械, そこで動いたモデル)。モデルが分からない記録は空の文字。"""
    at, machine, model = _answers.get((usage, (asked or "auto")[:200]), (0.0, "", ""))
    return (machine, model) if machine and since <= at and (until is None or at <= until) else None


def answer_here(node_id: str, turn: str) -> int:
    """その機械が起きるのを待っている依頼のうち、押した回（turn）の物だけを、待たせずにこの機械で答えさせる
    （起こすのは続ける。次の発言は起きた機械を使う。ほかの会話・ほかの人の待ちには触らない。回が分からなければ何も抜かない）。抜けた数。"""
    if not turn:
        return 0
    waiting = [one for one, whose in _waiting.get(node_id, {}).items() if whose == turn and not one.done()]
    for one in waiting:
        one.set_result(None)
    if turn not in _left:
        _left.append(turn)                  # 同じ回の次の依頼（道具の往復・待ちの行）も、待たない
    return len(waiting)


def stood(turn: str) -> dict | None:
    """その回（turn）で、代わりが答えた記録（返事の来歴の形）。無ければ None。回の印の無い依頼（OpenCode・外の呼び手）は引けない
    （用途や時刻で別の会話に付けない）。"""
    return next((dict(one["answered"]) for one in reversed(_stood) if turn and one["turn"] == turn), None)


async def _wake(node: dict, by: str = "", why: str = "") -> dict:
    """起こして待つ。この機械で答えられる依頼は、answer_here で途中で抜けられる。"""
    from app.models_mgmt import node_wake

    marks = {**({"by": by} if by else {}), **({"why": why} if why else {})}
    if not _stands.get():
        return await node_wake.wake(node, **marks)
    leave = asyncio.get_running_loop().create_future()
    waking = asyncio.ensure_future(node_wake.wake(node, **marks))
    _waiting.setdefault(node["id"], {})[leave] = _turn.get()
    try:
        await asyncio.wait({waking, leave}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        _waiting[node["id"]].pop(leave, None)
        if not waking.done():
            waking.cancel()              # 待つのをやめるだけ（起こす処理そのものは node_wake が 1 本で続ける）
    if leave.done():
        _skipped.set(True)
        return {"ok": False, "error": "待たずに、この機械で答えます"}
    return waking.result()


def _away(model: str) -> dict | None:
    """名指しのモデルが、この機械では動かせず、登録した別の機械の物なら、その機械（切にしてある機械も）。"""
    if not model or model == "auto" or (_local_candidate(model) is not None and not node_only.is_on(model)):
        return None
    owners = [n for n in nodes.list_nodes() if model in (n.get("models") or [])]
    return next((n for n in owners if n.get("enabled", True)), next(iter(owners), None))


def stand_in_note(node_id: str, code: str, model: str, machine: str = "") -> str:
    """返事のそばに出す 1 行（黙って替えない）。machine = 実際に答えた別の機械の名前（空ならこの機械）。"""
    asked = (nodes.get(node_id) or {}).get("name") or node_id or "選んだ機械"
    why = {"gaming": f"{asked} はゲーム中なので", "skipped": f"{asked} を待たずに",
           "model": f"{asked} で選んだモデルを使えなかったので"}.get(code, f"{asked} が使えないので")
    where = f"{machine} " if machine else nodes.self_name()
    return f"{why}、{where}の {model} で答えました" if model else f"{why}、{where.strip()}で答えました"


def unusable() -> str:
    """いま使えない機械と、その理由（どこも答えられなかったときの文に使う）。"""
    from app.models_mgmt import node_wake

    def why(node: dict) -> str:
        if not node.get("enabled", True):
            return "切にしてあります"
        if nodes.state(node["id"]).busy:
            return "ゲーム中"
        return "起こしている途中" if node_wake.is_waking(node["id"]) else "応答がありません"
    return "・".join(f"{n.get('name') or n['id']}（{why(n)}）" for n in nodes.list_nodes()
                    if not n.get("provider") and not nodes.on_this_machine(n) and not nodes.is_available(n))


def nothing_left(request: Any) -> HTTPException:
    """代わりの機械も、この機械も答えられなかったときの失敗: どの機械がなぜ使えないかと、この機械に何が足りないか。"""
    here = str(getattr(getattr(request, "state", None), "stand_trouble", "") or "")
    return HTTPException(status_code=503, headers={"Retry-After": "30"}, detail="。".join(
        part for part in (f"使える機械がありません: {unusable()}" if unusable() else "", here) if part) + "。")


def will_stand(request: Any, asked: str, usage: str) -> bool:
    """この依頼は、選んだ機械が使えなければ、この機械で答えるか。振り分けの前に 1 回確かめ、答えを expect_stand で覚える。"""
    headers = getattr(request, "headers", None) or {}
    named = bool(headers.get("x-control-deck-client") or headers.get("x-llm-usage"))
    return not is_relayed(request) and _may_stand(asked, usage, api=not named)


def _may_stand(asked: str, usage: str, *, api: bool) -> bool:
    # 背景の仕事（人が待っていない）は代わりにしない: この機械のメモリーを食うので、次の回に回す
    return not _background.get() and _away(asked) is not None and stands_in(usage, api=api)


def expect_stand(ok: bool, turn: str = "") -> None:
    """will_stand の答えと、どの回の依頼か（TURN_HEADER）を、この依頼（task）に覚える。起きるのを待つ間に抜けられるか・代わりに答えるかは、これで決まる。"""
    _stands.set(ok)
    _refused_by.set("")
    _turn.set(str(turn or "")[:64])
    _skipped.set(bool(turn) and turn in _left)          # もう「今すぐ答える」を押した回の続き（道具の往復）は、起こして待たない


def standing(model: str, usage: str = "", *, sure: bool = True) -> dict | None:
    """名指しのモデルの機械がいま使えず、起こして待つ見込みも無く、この機械が代わりに答える見込みなら、その既定のモデル（local_llm の行）。
    待ちの行を、実際に答えるモデルに合わせるため（振り分けはしない・記録も残さない）。sure=False は、起こして使う見込みの間も返す
    （起きない・「今すぐ答える」を押す、でこの機械が答えることになっても収まるように、会話を畳む窓を決めるため）。"""
    from app.models_mgmt import gateway, node_wake, usage_placement

    node = _away(model)
    if node is None or any(nodes.is_available(n) for n in nodes.nodes_serving(model)):
        return None
    left = bool(_turn.get()) and _turn.get() in _left
    if sure and not left and (node_wake.is_waking(node["id"]) or may_wake(node, model)):
        return None                     # 起こして使う
    if _background.get() or not stands_in(usage or usage_placement.current_usage()):
        return None
    try:
        return gateway.resolve_instance("auto", eligible=lambda item: not node_only.is_on(str(item.get("alias") or "")))
    except HTTPException:
        return None


def stand_in(request: Any, payload: dict, *, asked: str, usage: str = "", confidential: bool = False) -> tuple[dict | None, list[Candidate]] | None:
    """選んだモデルの機械が使えなかった依頼を、代わりに答える先。答えない決まりなら None（元の失敗を返す）。順番を決めるのはここだけ:
    ① この機械の既定のモデル（local_llm の行）。② それが使えない（モデルが無い・依頼が収まらない・画像を読めない・メモリーが足りず今は載らないと
    分かっている）ときは、起きている手元の別の機械（読み込み済みで空きのある物。ゲーム中・外の機械・クラウドへは回さない）。
    まだ読み込んでいないモデルを別の機械に読み込ませるのは、この機械では答えられない（ほかに道が無い）ときだけ。
    守る資料の依頼（confidential）は、選んだ機械とこの機械まで。選んでいない機械へは回さず、理由を返す。
    返すのは（この機械のモデル, 先に試す別の機械）。メモリーだけが足りないときは両方を返す（別の機械が全部だめなら、この機械で空きを待つ）。
    だれが答えたかの記録（stood）は、実際に答える機械が決まってから settle_stand が書く。"""
    from app.models_mgmt import auto_spread, compaction, gateway, vram_gate
    from app.workflows import chat_compaction

    node = _away(asked) if _stands.get() else None
    if node is None:
        return None
    machine = node.get("name") or node["id"]
    try:
        instance = gateway.resolve_instance("auto", eligible=lambda item: not node_only.is_on(str(item.get("alias") or "")))
    except HTTPException:
        instance = None
    trouble, advice, short = "この機械には、使えるモデルがありません" if instance is None else "", "", None
    if instance is not None:
        alias, window = str(instance["alias"]), compaction.window_of(instance)
        said = sum(chat_compaction.estimate_tokens(m) for m in payload.get("messages") or [] if isinstance(m, dict))
        if window and said > window:
            trouble = f"この機械の {alias} には、この会話は長すぎます（約 {said} トークン・上限 {window}）"
            advice = f"{machine} が使えるようになってから送り直すか、新しい会話で続けてください"
        elif _has_images(payload) and not gateway.instance_sees_images(instance):
            trouble = f"この機械の {alias} は画像を読めません"
            advice = f"画像を外して送り直すか、{machine} が使えるようになってから送ってください"
        else:
            short = vram_gate.shortfall(instance)
            if short is not None:
                trouble = (f"この機械の {alias} は、メモリーがあと約 {(short.need - (short.free or 0)) / vram_gate.GIB:.1f} GiB 足りません"
                           f"（空き {(short.free or 0) / vram_gate.GIB:.1f} GiB・必要 {short.need / vram_gate.GIB:.1f} GiB）")
    others = [c for c in auto_spread.elsewhere(payload, unloaded=short is None) if c.id != node["id"]] \
        if trouble and not confidential and auto_spread.enabled() else []
    if hasattr(request, "state"):
        request.state.stand_trouble = trouble
    if trouble and not short and not others:
        kept = "守る資料の依頼なので、選んでいない機械へは回しません。" if confidential else ""
        if instance is None:
            return None
        raise HTTPException(status_code=503, headers={"Retry-After": "30"}, detail=f"{machine} が使えません。{trouble}。{kept}{advice}")
    # ゲーム中と言うのは、相手がそう名乗ったときだけ（返事の途中で切れた機械も busy の印が付くが、理由は aborted）
    busy = nodes.state(node["id"])
    # この依頼に、機械は答えたが、モデルの起動などに失敗した。機械ごと使えないのとは分けて書く
    refused = _refused_by.get() == node["id"] or nodes.refused(node)
    code = ("skipped" if _skipped.get() else "gaming" if busy.busy and busy.busy_reason not in ("aborted", "")
            else "model" if refused else "down")
    first = others[0] if others else None
    _record(model=asked, chosen=first.id if first else nodes.LOCAL_ID, stand_in=first.model if first else str(instance["alias"]),
            reason=f"{code}（{trouble}）" if trouble else code)
    if hasattr(request, "state") and node["id"].isascii():
        request.state.stood_in = f"{node['id']};{code}"
    return (None if trouble and not short else instance), others


def settle_stand(request: Any, answered: Candidate | None, model: str) -> None:
    """代わりに答える機械が決まった（answered = 別の機械の候補。この機械なら None）。その回の来歴の 1 行になる記録を残す。"""
    asked, _, code = str(getattr(getattr(request, "state", None), "stood_in", "") or "").partition(";")
    if not asked or not _turn.get():
        return                          # 回の印の無い依頼（OpenCode・外の呼び手）は、どの返事の物か分からないので残さない
    there = ((answered.node or {}).get("name") or answered.id) if answered is not None else ""
    _stood.append({"turn": _turn.get(), "answered": {"machine": there or nodes.self_name(), "model": model, "away": answered is not None, "auto": False,
                                                     "note": stand_in_note(asked, code, model, there)}})


def _wakes(node: dict, usage: str, *, model: str = "", need: str = "") -> bool:
    """この用途の依頼のために起こしてよい機械か（起こしてよいかの表と、起こした後に使えるか）。見るだけ。"""
    who, by = asker(usage)
    return wake.ask(node, who, wake.LLM, by=by, model=model, need=need).ok and _useful(node, False)


def _useful(node: dict, confidential: bool) -> bool:
    """起きれば、この依頼に使える機械か。"""
    if nodes.is_hand(node):
        return True
    if confidential:
        return False
    from app.security.offline import ensure_external_allowed

    try:
        ensure_external_allowed("外部のノードへの LLM 送信")
    except Exception:  # noqa: BLE001 - 止められているなら起こしても使えない
        return False
    return True


async def wake_asleep(model: str, asleep: list[dict], usage: str, *, confidential: bool = False, need: str = "") -> bool:
    """そのモデルを持つノードが asleep（応答なし・起こせる）しか無いとき、自動で起こして起きるまで待つ。起きたら True。
    起こしてよいかは placement/wake.py の表。起こしても使えない（守る資料で手元でない・外への送信が止められている）ものも
    起こさず False（呼び出し側が元の失敗を返す。他のノード・手元があれば plan_sync がそちらへ振っている）。起こさなかった訳は _unmet に覚える。
    ゲームをする機械は最後に見て、先の機械を聞いてから起こすなら起こさない。need は、人がその機械を選んだ（用途の割り当て）とき。並びは選んだ順のまま。"""
    if _skipped.get():
        return False                    # 「この機械で今すぐ答える」を押した依頼: 割り当ての列の機械も、もう起こして待たない
    who, by = asker(usage)
    if who == wake.BACKGROUND:
        # 頻繁な入り切りを避ける: 背景の仕事のためだけには起こさない。次に起きている時か、人が頼んだ時に動く（docs/design-power-and-handover.md 2.2）
        _record(model=model, chosen=None, skipped="背景の仕事なので、休んでいる機械は起こしません", confidential=confidential)
        return False
    for node in asleep if need else sorted(asleep, key=lambda one: nodes.games(one) is not False):
        held = _unmet.get()
        if nodes.games(node) is not False and held is not None and held[1].ask and nodes.games(held[0]) is False:
            break
        answer = await asyncio.to_thread(wake.ask, node, who, wake.LLM, by=by, model=model, need=need)
        if not answer.ok:
            if (held is None or answer.ask and not held[1].ask) and (answer.ask or answer.code in ("limit", "missed", "skip") and who != wake.ADDON) and _useful(node, confidential):
                _unmet.set((node, answer))
                if answer.code == "ask":            # 手元で続けられるときも、聞いておく（起きれば、次の依頼から使う）
                    _note_ask(node, answer)
            continue
        if not _useful(node, confidential):
            continue
        result = await _wake(node, by, answer.need)
        _record(model=model, chosen=None, skipped=f"{node['id']} を Wake-on-LAN で起こしました{f'（{answer.need}）' if answer.need else ''}"[:200] if result["ok"]
                else f"{node['id']} を起こせませんでした: {result['error']}"[:200], confidential=confidential)
        if result["ok"]:
            return True
        if _skipped.get():
            return False
    return False


async def guard_external(request: Request, payload: dict, plan: list[Candidate] | None) -> list[Candidate] | None:
    """外（手元でないノード＝RunPod など）が候補に入るときは、クラウドと同じ関所（守るデータの指紋）を通す。
    一致したら外の候補を外す（手元だけに回す）。照合できない（索引が作れない）ときも外す（fail-closed）。
    手元の候補が残らなければ 403 を返す。"""
    if not plan or all(c.hand for c in plan):
        return plan
    from app.models_mgmt import content_guard

    try:
        index = await content_guard.ensure_ready()
        matched, _docs = content_guard.inspect(payload, index)
    except content_guard.IndexUnavailable:
        matched = 1
    if not matched:
        return plan
    _audit_log.warning("audit action=gateway.protected_content_blocked_node model=%s result=denied", str(payload.get("model") or "")[:120])
    kept = [c for c in plan if c.hand]
    if not kept:
        await content_guard.refuse_protected_content(request, payload)      # 403（または照合できないときの 503）
        raise HTTPException(status_code=403, detail=content_guard.REFUSAL)
    return kept


def decisions() -> list[dict]:
    return list(_decisions)[-20:]


def _local_role_candidate(model: str, role: str) -> Candidate | None:
    """埋め込み・reranker・音声認識・音声合成の、この機械の候補。"""
    if role == "llm":
        return _local_candidate(model)
    from app.models_mgmt import gateway_infer

    state = gateway_infer.local_state(model, role)
    if state is None:
        return None
    loaded, slots = state
    return Candidate(nodes.LOCAL_ID, None, loaded, slots, 0.0, False, 0.0 if loaded else LOCAL_SWITCH_COST_MS, True)


def _placed_candidate(item: dict, model: str, confidential: bool, data_class: str) -> tuple[Candidate | None, str, int, dict]:
    """用途の割り当ての候補 1 つ。(候補, 使えない・飛ばす理由, その HTTP の状態, 判断に使った台帳の値)。
    外部の機械は守る資料・鍵の会話・オフラインでは使わない。条件（machine_ledger.CONDITIONS）は台帳の値で判定し、値が古ければ通さない。"""
    from app.models_mgmt import machine_ledger

    node = nodes.get(item["node"])
    if node is None or not node.get("enabled", True):
        return None, "割り当てた機械が登録されていません", 503, {}
    name = node.get("name") or node["id"]
    ledger = machine_ledger.entry(node["id"]) or {}
    seen = {"status": ledger.get("status"), "busy_reason": ledger.get("busy_reason"), "slots": f"{ledger.get('slots_busy')}/{ledger.get('slots_total')}",
            "age_s": ledger.get("age_s")}
    target = _placed_model(item, node, model)
    if not target or target not in (node.get("models") or []):
        return None, f"機械 {name} にモデル {target or '（未指定）'} がありません", 503, seen
    if confidential and not nodes.is_hand(node):
        return None, f"機械 {name} は外部の機械です。守る資料・鍵の会話は手元（この PC と自分の機械）だけで動かします", 403, seen
    if not nodes.is_available(node):
        why = f"ゲーム・配信中（{ledger.get('busy_reason')}）" if ledger.get("game") else "使えません（応答なし・休んでいる・外れています）"
        return None, f"機械 {name} が{why}", 503, seen
    for condition in item.get("when") or []:
        ok, reason = machine_ledger.check(condition, ledger)
        if not ok:
            return None, f"機械 {name} は条件「{machine_ledger.CONDITIONS.get(condition, (condition,))[0]}」に合わない（{reason}）", 503, seen
    if not nodes.is_hand(node):
        from app.models_mgmt import runpod, runpod_auto
        from app.security.offline import ensure_external_allowed

        if runpod.is_runpod_node(node) and (held := outside_held(target)) is not None:
            return None, f"機械 {name} は家の外の機械です（{held.detail if isinstance(held.detail, str) else held.detail['message']}）", held.status_code, seen
        if runpod.requires_class(node) and not runpod_auto.is_public(data_class):
            return None, f"機械 {name} は外部の GPU です。資料の区分が分からない要求は回しません", 403, seen
        try:
            ensure_external_allowed("外部のノードへの LLM 送信")
        except Exception:  # noqa: BLE001
            return None, f"機械 {name} は外部の機械で、いまは外への送信が止められています", 503, seen
    cand = _remote_candidate(node, target)
    cand.model = target
    return cand, "", 200, seen


def takes(item: dict, model: str, usage: str, *, background: bool = False) -> bool:
    """用途の割り当ての候補 1 つが、いま頼めば受けるか（眠っていても、使うと起こす機械は受ける）。見るだけ。"""
    if _placed_candidate(item, model, False, "")[0] is not None:
        return True
    node = nodes.get(item["node"])
    return node is not None and not background and not item["when"] and nodes.is_wakeable(node) and _wakes(node, usage, need=wake.CHOSEN)


def owner(model: str) -> dict | None:
    """名指しのモデルを持つ別の機械（この機械では動かせないときだけ。自動・この機械のモデルなら None）。"""
    return _away(model)


def elsewhere(model: str) -> bool:
    """この機械に無く、登録した別の機械だけが持つモデルの名指しか。"""
    return bool(model) and model != "auto" and nodes.has_remote_alias(model) and _local_candidate(model) is None


def _placed_model(item: dict, node: dict, model: str) -> str:
    """用途の割り当ての候補で、実際に使うモデル名。割り当てた機械が持つモデルを名指しした依頼は、その名前のまま（黙って別のモデルに替えない）。
    モデルを決めていない割り当てで「自動」なら、読み込み済みの物を先に選ぶ。"""
    owned = node.get("models") or []
    if model in owned and elsewhere(model):
        return model
    target = item["model"] or ("" if model == "auto" else model)
    return target or next((m for m in owned if nodes.has_loaded(node, m)), next(iter(owned), ""))


def placed_target(usage: str, model: str) -> list[tuple[str, str]]:
    """用途の割り当ての候補の (ノード id, そのノードでのモデル名)。割り当てが無ければ空。"""
    from app.models_mgmt import usage_placement

    placement = usage_placement.resolve(usage) if usage else None
    return [(c["node"], _placed_model(c, nodes.get(c["node"]) or {}, model)) for c in (placement or {}).get("chain", [])]


def destination(model: str, usage: str = "") -> tuple[dict, str] | None:
    """この依頼が行く見込みの (別の機械のノード, そこでのモデル名)。この機械で動くなら None。振り分けはせず、記録も残さない。
    文脈の長さ・画像の可否・待ちの表示・下ごしらえが、行き先のモデルで決まるようにするため。眠っていても、使うと起こす機械は行き先に数える。"""
    from app.models_mgmt import gateway, machine_ledger, usage_placement

    def ready(node: dict | None, rouse: bool = True, need: str = "") -> bool:
        return node is not None and (nodes.is_available(node) or (rouse and may_wake(node, name, need)))

    def meets(item: dict, node: dict) -> bool:          # 条件は、振り分け（_placed_candidate）と同じ台帳の判定で
        ledger = machine_ledger.entry(node["id"]) if item["when"] else None
        return not item["when"] or ledger is not None and all(machine_ledger.check(one, ledger)[0] for one in item["when"])

    if not nodes.list_nodes():
        return None                 # 大半の環境はここで終わる（登録した機械が無い）
    named = str(model or "auto")
    name = gateway.settle_auto(named)
    only_there = elsewhere(named)
    placement = usage_placement.resolve(usage or usage_placement.current_usage())
    for item in placement["chain"]:
        node = nodes.get(item["node"])
        target = _placed_model(item, node, named) if node else ""
        if ready(node, not item["when"], wake.CHOSEN) and meets(item, node) and target in (node.get("models") or []) and not (only_there and target != named and placement["last"] == "auto"):
            return node, target
    if elsewhere(name) or node_only.is_on(name):
        serving = nodes.nodes_serving(name)
        found = next((n for n in serving if nodes.is_available(n)), None) or next((n for n in serving if ready(n)), None) or next(iter(serving), None)
        return (found, name) if found else None
    return None


def tools_ready(base_url: str, model: str) -> bool:
    """別の機械で動く依頼で、そのモデルに道具を渡してよいか（その機械の申告）。"""
    from app.models_mgmt import gateway

    found = destination(model) if gateway.is_gateway_url(base_url) else None
    return bool(found and nodes.fact_of(*found).get("tools"))


def _has_images(payload: dict) -> bool:
    return any(isinstance(part, dict) and part.get("type") == "image_url" for m in payload.get("messages") or [] if isinstance(m, dict)
               for part in (m.get("content") if isinstance(m.get("content"), list) else []))


def _plan_placed(model: str, intent: str, confidential: bool, data_class: str, placement: dict, usage: str = "", asked: str = "") -> list[Candidate] | None:
    """用途の割り当て（usage_placement）で候補の順番を決める。chain を上から見て、条件に合い使える候補を順に並べ、最後の手段（last）を足す:
    auto = 今の動き（通常の振り分け）、local = この PC、wait = 候補が全部だめなら待つ・503 + Retry-After（この PC へ落とさない）、refuse = 待たず断る。
    各候補を使った・飛ばした理由と、判断に使った台帳の値は振り分けの記録（decisions）へ残す。
    asked は読み替える前の名前（「自動」がこの機械に無く、別の機械のモデル名になっていても、割り当ては「自動」として当てる）。"""
    named = asked or model
    chain, last = placement["chain"], placement["last"]
    if not chain and last == "local":
        if node_only.is_on(model):
            raise HTTPException(status_code=409, detail=f"モデル {model} は「この PC では動かさない」設定なので、用途の割り当て「この PC」では使えません")
        if model and model != "auto" and _local_candidate(model) is None and nodes.has_remote_alias(model):
            return plan_sync(model, intent, confidential, data_class)      # この PC に無く手元のノードだけが持つモデル（PR #1198）。回せる先はそこだけ
        return None
    cands: list[Candidate] = []
    log: list[dict] = []
    denied, held = "", None
    only_there = last == "auto" and elsewhere(named)
    for item in chain:
        cand, reason, status, seen = _placed_candidate(item, named, confidential, data_class)
        if cand is not None and only_there and cand.model != named:
            cand, reason = None, f"選んだモデル {model} を持っていないので、持っている機械へ回します"      # 名指しを黙って別のモデルに替えない
        log.append({"node": item["node"], "model": item["model"], "picked": cand is not None, "reason": reason, "ledger": seen})
        if cand is not None:
            cand.wait = last == "wait"
            if not any(c.id == cand.id and c.model == cand.model for c in cands):
                cands.append(cand)
        elif status == 403:
            denied = reason
        elif status == 409:              # 家の外へ送る前に聞く決まり。ほかの機械で続けられなければ、聞く
            held = outside_held(_placed_model(item, nodes.get(item["node"]) or {}, named))
    rest: list[Candidate] = []
    failure: HTTPException | None = None
    if last == "auto":
        try:
            plain = plan_sync(model, intent, confidential, data_class)
        except HTTPException as exc:
            plain, failure = [], exc
        if plain is None:
            local = _local_candidate(model) if model and model != "auto" else None
            plain = [local or Candidate(nodes.LOCAL_ID, None, False, 1, 0.0, False, LOCAL_SWITCH_COST_MS, True)]
        rest = [c for c in plain if not any(c.id == p.id and not c.model for p in cands)]
    elif last == "local":
        if node_only.is_on(model):
            raise HTTPException(status_code=409, detail=f"モデル {model} は「この PC では動かさない」設定なので、最後の手段「この PC」へは回せません")
        rest = [_local_candidate(model) or Candidate(nodes.LOCAL_ID, None, False, 1, 0.0, False, LOCAL_SWITCH_COST_MS, True)]
    ordered = _spare_this_machine(cands + rest)
    _record(model=model, usage=usage, last=last, placement=log, chosen_plan=[c.id for c in ordered], confidential=confidential)
    if not ordered:
        if denied and confidential:
            _audit_log.warning("audit action=gateway.usage_placement_denied model=%s result=denied", model[:120])
            raise HTTPException(status_code=403, detail=f"{denied}（用途の割り当て）")
        if held is not None or failure is not None:
            raise held or failure
        reasons = " / ".join(e["reason"] for e in log if e["reason"]) or "候補がありません"
        tail = "。この PC へは回しません（用途の割り当て）。あとで再試行してください" if last == "wait" else "（用途の割り当て: 断る）"
        raise HTTPException(status_code=503, detail=f"{reasons}{tail}", headers={"Retry-After": "30"} if last == "wait" else None)
    return ordered


def plan_sync(model: str, intent: str, confidential: bool, data_class: str = "", *,
              role: str = "llm", expect_dim: int = 0, usage: str = "", asked: str = "") -> list[Candidate] | None:
    """振り分けの候補（順に試す）。None = ノードが関わらない（従来どおりこの機械へ）。守る資料で使える手元が無ければ HTTPException。
    data_class は要求が名乗る資料の区分。Pod のノードとお任せで作った endpoint は、送ってよい区分（public・open・dev）を名乗る要求にだけ振る
    （区分が分からない要求は RunPod へ回さない）。"""
    role_placement: dict | None = None
    if usage:
        from app.models_mgmt import usage_placement

        placement = usage_placement.resolve(usage)
        if placement["chain"] or placement["last"] != "auto":
            if role == "llm":
                return _plan_placed(model, intent, confidential, data_class, placement, usage, asked)
            role_placement = placement
    if role == "llm" and (not model or model == "auto"):
        return None
    serving = nodes.nodes_serving(model) if role == "llm" else nodes.nodes_serving_role(model, role)
    only_nodes = role == "llm" and node_only.is_on(model)      # 「この PC では動かさない」: この機械の候補を作らない
    local = None if only_nodes else _local_role_candidate(model, role)
    if not serving:
        if only_nodes:
            raise HTTPException(status_code=503, detail=f"モデル {model} は別の機械でだけ使う設定ですが、持っているノードがありません",
                                headers={"Retry-After": "30"})
        if role_placement and role_placement["chain"] and role_placement["last"] in ("wait", "refuse"):
            _apply_role_placement([], role_placement, model)       # その機械だけ: 持つ機械が無ければ 503
        return None
    if role == "embedding" and expect_dim:
        # 次元の違うノードへは振らない（索引のベクトルが壊れる）。申告が無い（0）ものは返ってきた長さで確かめる
        same = [n for n in serving if nodes.node_dim(n, model) in (0, expect_dim)]
        if not same and local is None:
            raise HTTPException(status_code=409, detail=f"埋め込み {model} の次元が違うノードしかありません（{expect_dim} 次元が要ります）")
        serving = same
        if not serving:
            return None
    cands = [_remote_candidate(n, model) if role == "llm" else _remote_role_candidate(n)
             for n in serving if nodes.is_available(n)]
    excluded_unhealthy = len(serving) - len(cands)
    class_blocked, held = False, None
    if confidential:
        cands = [c for c in cands if c.hand]
    else:
        # 手元でないノード（external）は外への送信と同じ扱い: 秘密の会話・オフラインでは使わない
        from app.security.offline import ensure_external_allowed

        from app.models_mgmt import runpod, runpod_auto

        kept: list[Candidate] = []
        for c in cands:
            if c.hand:
                kept.append(c)
                continue
            if runpod.requires_class(c.node or {}) and not runpod_auto.is_public(data_class):
                class_blocked = True          # 区分が分からない要求は RunPod へ回さない
                continue
            if runpod.is_runpod_node(c.node or {}) and (held := outside_held(model, quiet=role != "llm" or local is not None)) is not None:
                continue
            try:
                ensure_external_allowed("外部のノードへの LLM 送信")
            except Exception:  # noqa: BLE001 - 止められたら候補から外す
                continue
            kept.append(c)
        cands = kept
    if local is not None:
        cands.append(local)
    if not cands and class_blocked:
        if not _looking.get():
            _audit_log.warning("audit action=gateway.runpod_class_unknown model=%s result=denied", model[:120])
        raise HTTPException(status_code=403, detail="資料の区分が分からないので RunPod（外部の GPU）へは回しません。送ってよい区分（public・open・dev）を付けるか、手元のモデルを使ってください")
    if not cands and held is not None:
        raise held
    if not cands:
        blocked = next((n for n in serving if n.get("provider")), None)
        if blocked is not None and not confidential:
            from app.models_mgmt import runpod

            reason = runpod.block_reason()
            if reason:
                raise HTTPException(status_code=503, detail=f"RunPod は使えません: {reason}", headers={"Retry-After": "30"})
        if confidential:
            _audit_log.warning("audit action=gateway.confidential_node_unavailable model=%s result=denied", model[:120])
            raise MachineDown(status_code=503, detail="守る資料の仕事を受けられる手元のノードがありません（クラウドへは回しません）",
                              headers={"Retry-After": "30"})
        suffix = "。この PC へは回しません（別の機械だけで使う設定）。あとで再試行してください" if only_nodes else ""
        raise MachineDown(status_code=503, detail=f"モデル {model} を持つノードが使えません"
                                                   f"（{excluded_unhealthy} 台が外れています）{suffix}", headers={"Retry-After": "30"})
    ordered = order(cands, model=model, intent=intent, chat_main=nodes.settings()["chat_main_node"])
    return _apply_role_placement(ordered, role_placement, model) if role_placement else ordered


def _apply_role_placement(ordered: list[Candidate], placement: dict, model: str) -> list[Candidate]:
    """埋め込み・並べ直し・音声: 用途の割り当てで順番だけを変える（モデルは読み替えない。別のモデルのベクトルは索引を壊すため）。
    chain の順に機械を先頭へ。last が local なら この PC だけ（無ければそのまま）、wait・refuse なら chain の機械だけ（無ければ 503）。"""
    chain_ids = [c["node"] for c in placement["chain"]]
    last = placement["last"]
    if not chain_ids and last == "local":
        return [c for c in ordered if c.node is None] or ordered
    first = [c for i in chain_ids for c in ordered if c.id == i]
    if last in ("wait", "refuse") and chain_ids:
        if not first:
            raise HTTPException(status_code=503, detail=f"{model} を持つ指定の機械が使えません（用途の割り当て: この PC へは回しません）",
                                headers={"Retry-After": "30"} if last == "wait" else None)
        return first
    if last == "local":
        return first + [c for c in ordered if c.node is None]
    return first + [c for c in ordered if c.id not in chain_ids]


async def _settle_wakeable(model: str, usage: str) -> None:
    """応答が途切れた直後（まだ眠ったと決まっていない）の、起こせる機械を確かめ直す。関わる機械（割り当て・そのモデルを持つ機械）だけ。"""
    def unsure() -> list[dict]:
        names = {node_id for node_id, _ in placed_target(usage, model)} | ({n["id"] for n in nodes.nodes_serving(model)} if elsewhere(model) else set())
        return [n for n in nodes.list_nodes() if n["id"] in names and nodes.view(n)["status"] == "cooldown" and nodes.is_wakeable(n)]

    for node in await asyncio.to_thread(unsure):
        await nodes.probe(node)


def _asleep_placed(model: str, usage: str) -> list[dict]:
    """用途の割り当ての機械がどれも使えないとき、その中の眠っている機械。条件つきの候補（when）は入れない（起こしても条件に合うとは限らない）。"""
    from app.models_mgmt import usage_placement

    chain = usage_placement.resolve(usage)["chain"] if usage else []
    found = [(c, nodes.get(c["node"])) for c in chain]
    if any(n is not None and nodes.is_available(n) for _, n in found) or (elsewhere(model) and any(nodes.is_available(n) for n in nodes.nodes_serving(model))):
        return []
    return [n for c, n in found if n is not None and not c["when"] and _placed_model(c, n, model) in (n.get("models") or []) and nodes.is_wakeable(n)]


def _asleep_after(model: str, usage: str, named: str, status: int) -> tuple[bool, str, list[dict]]:
    """振り分けが断った後に、起こせば使える機械: (用途の割り当てに従ったか, モデル, 機械)。割り当てがあれば、割り当てた機械だけ（他の機械は起こさない）。"""
    placed = placed_target(usage, named) if status == 503 else []
    if placed:
        return True, placed[0][1], [n for node_id, wake_model in placed for n in nodes.asleep_nodes(wake_model) if n["id"] == node_id]
    return False, model, nodes.asleep_nodes(model)


async def _wake_placed(model: str, usage: str, confidential: bool) -> None:
    """用途の割り当ての機械がどれも使えず、その中に眠っている機械があれば、最後の手段（この機械など）へ落ちる前に起こす。
    起きなければ、割り当ての最後の手段に従う。"""
    waiting = await asyncio.to_thread(_asleep_placed, model, usage)
    if waiting:
        await wake_asleep(model, waiting, usage, confidential=confidential, need=wake.CHOSEN)


async def _plan_here(model: str, intent: str) -> list[Candidate] | None:
    """別の機械の AONEXIS から回ってきた依頼: この機械の中（ランタイムと、loopback に登録した実行環境）だけで動かす。
    用途の割り当てを当てると、互いを登録した 2 台の間を往復し続ける。無いモデルは、既定に替えず断る。"""
    def plan() -> list[Candidate] | None:
        local = _local_candidate(model) if model and model != "auto" else None
        if not model or model == "auto" or (local is not None and not node_only.is_on(model)):
            return None
        cands = [_remote_candidate(n, model) for n in nodes.nodes_serving(model) if nodes.on_this_machine(n) and nodes.is_hand(n) and nodes.is_available(n)]
        return order(cands, model=model, intent=intent, chat_main="")

    found = await asyncio.to_thread(plan)
    if found == []:
        raise HTTPException(status_code=404, detail=f"モデル {model} は、頼まれた機械にありません（一覧を取り直すまで少し待つか、別のモデルを選んでください）")
    return found


async def plan_with_wake(model: str, intent: str, confidential: bool, data_class: str = "", usage: str = "", *, here: bool = False, asked: str = "") -> list[Candidate] | None:
    """plan_sync に、asleep（応答なし・起こせる）ノードだけが持つモデルを起こして待ってから振り直す処理を足したもの
    （ゲートウェイと Add-on 用 AI が同じ入口を使う）。他のノード・手元が使えるなら plan_sync が先にそちらへ振るので、起こすのは最後の手段。
    用途の割り当てが指す機械だけは、眠っていれば先に起こす。here = 別の機械から回ってきた依頼（この機械の中だけで動かす）。asked = 「自動」を読み替える前の名前。"""
    named = asked or model
    _unmet.set(None)
    if here:
        return await _plan_here(model, intent)
    if await asyncio.to_thread(nodes.list_nodes):
        await _settle_wakeable(named, usage)
        await _wake_placed(named, usage, confidential)
    try:
        return await asyncio.to_thread(lambda: plan_sync(model, intent, confidential, data_class, usage=usage, asked=named))
    except HTTPException as exc:
        placed, wake_model, asleep = await asyncio.to_thread(_asleep_after, model, usage, named, exc.status_code)
        if not placed and exc.status_code == 503 and node_only.is_on(model) and not await asyncio.to_thread(nodes.nodes_serving, model):
            # 別の機械でだけ使う設定のモデルを、どのノードも持っていない: 取ってよいノードがあれば共有から取らせて「取得中」と知らせる
            fetching = await node_cache.ensure(model)
            if fetching is not None:
                raise HTTPException(status_code=503, detail=fetching["message"],
                                    headers={"Retry-After": "30", "X-Model-Fetch": fetching["state"], "X-Model-Fetch-Node": fetching["node"]}) from exc
        if not asleep or not await wake_asleep(wake_model, asleep, usage, confidential=confidential, need=wake.CHOSEN if placed else ""):
            raise await asyncio.to_thread(_refusal, exc) from exc
        return await asyncio.to_thread(lambda: plan_sync(model, intent, confidential, data_class, usage=usage, asked=named))


@dataclass(frozen=True)
class Outlook:
    """いま頼むと、だれが受けるか（look の答え）。node が None ならこの機械。how: ""（そのまま）・wake（起こして使う）・stand（選んだ機械が使えず、代わり）・refuse（断る）。"""
    node: dict | None
    model: str
    how: str = ""
    detail: str = ""


def look(model: str, usage: str, *, background: bool = False, api: bool = False) -> Outlook:
    """この依頼をいま頼むと、だれが受けるか。送らない・起こさない・記録しない。順番も決め方も、ゲートウェイが通る関数をそのまま呼ぶ
    （settle_auto → _asleep_placed → plan_sync → _asleep_after → auto_spread.spread → stand_in。plan_with_wake と gateway_chat の順）。
    background = 人の待っていない仕事（予約で始まったワークフローなど。背景の用途は自分で分かる）。api = 名乗らない外からの呼び手。
    中身で決まる事（守る資料・画像・長さ）は、短い普通の文を送る時の答え。"""
    marks = [(mark, mark.set(value)) for mark, value in ((_looking, True), (_background, background or usage in BACKGROUND_USAGES), (_stands, False), (_skipped, False), (_refused_by, ""), (_turn, ""))]
    try:
        return _look(str(model or "auto"), usage, api)
    finally:
        for mark, token in reversed(marks):
            mark.reset(token)


def _look(asked: str, usage: str, api: bool) -> Outlook:
    from app.models_mgmt import auto_spread, gateway, local_llm, weights

    name, stands = gateway.settle_auto(asked), _may_stand(asked, usage, api=api)
    payload = {"model": name, "messages": []}

    def wakes(asleep: list[dict], model: str, need: str) -> dict | None:          # 起こす順は wake_asleep と同じ
        return next((node for node in (asleep if need else sorted(asleep, key=lambda one: nodes.games(one) is not False)) if _wakes(node, usage, model=model, need=need)), None)

    try:
        node = wakes(_asleep_placed(asked, usage), asked, wake.CHOSEN) if nodes.list_nodes() else None
        if node is not None:
            return Outlook(node, dict(placed_target(usage, asked)).get(node["id"], ""), "wake")
        try:
            plan = plan_sync(name, "chat", False, usage=usage, asked=asked)
        except HTTPException as exc:
            placed, wake_model, asleep = _asleep_after(name, usage, asked, exc.status_code)
            node = wakes(asleep, wake_model, wake.CHOSEN if placed else "")
            if node is None:
                raise
            return Outlook(node, wake_model, "wake")
        plan = auto_spread.spread(payload, plan, asked=asked, usage=usage)
        if plan and plan[0].node is not None:
            return Outlook(plan[0].node, plan[0].model or name)
        found = local_llm.find(name) if name != "auto" else None
        if found is not None and not weights.usable(found):          # resolve_instance は、重みが無いと利用者へ知らせる。見るだけでは知らせない
            return Outlook(None, "", "refuse", str(found.get("weights_reason") or "モデルのファイルがありません"))
        return Outlook(None, str(gateway.resolve_instance(name)["alias"]))
    except MachineDown as exc:
        if not stands:
            return Outlook(None, "", "refuse", str(exc.detail))
        _stands.set(True)
        try:
            stood = stand_in(None, payload, asked=asked, usage=usage)
        except HTTPException as failed:
            return Outlook(None, "", "refuse", str(failed.detail))
        if stood is None:
            return Outlook(None, "", "refuse", str(exc.detail))
        instance, others = stood
        return Outlook(others[0].node, others[0].model, "stand") if others else Outlook(None, str(instance["alias"]), "stand")
    except HTTPException as exc:
        return Outlook(None, "", "refuse", str(exc.detail))


_lined: dict[str, int] = {}          # 機械 → 枠が空くのを、送る前に待っている依頼の数（_wait_for_slot）


def crowd(node: dict) -> int:
    """その機械に今ある依頼の数（送った物と、枠が空くのを待っている物）。枠の数で頭打ちにしないので、slots_total を引けば待ちの数。"""
    at = nodes.state(node["id"])
    return max(at.inflight, at.slots_busy_remote) + _lined.get(node["id"], 0)


async def _wait_for_slot(node: dict, model: str) -> None:
    """枠が空くまで待つ（待っている間は、待ちの数に入れる）。"""
    if nodes.slots_busy(node) < nodes.slots_total(node):
        return
    _lined[node["id"]] = _lined.get(node["id"], 0) + 1
    try:
        await _until_free(node, model)
    finally:
        _lined[node["id"]] -= 1


async def _until_free(node: dict, model: str) -> None:
    """node_only のモデルだけ: ノードの枠（並列数）が埋まっているあいだ待つ。断って再試行させるより、空き次第すぐ流す方が速い
    （枠を超えて送るとノード側の待ちになり、時間切れ・中断の原因になる）。待っているあいだにノードが外れたら _Retry、上限を超えたら 503。
    最後の確認から _relay の inflight 加算までの間に await は無いので、同時の要求が同じ枠を取り合うことはない。"""
    deadline = time.monotonic() + NODE_ONLY_WAIT_S
    while nodes.slots_busy(node) >= nodes.slots_total(node):
        if not nodes.is_available(node):
            raise _Retry
        if time.monotonic() >= deadline:
            raise HTTPException(status_code=503, detail=f"モデル {model} を持つノードの枠が埋まっています。あとで再試行してください",
                                headers={"Retry-After": "10"})
        await asyncio.sleep(NODE_ONLY_POLL_S)


def _announce_abort(cand: Candidate, model: str) -> None:
    """振り分けた仕事が中断・失敗した知らせを板へ貼る（状態の札だけ。本文・プロンプトは載せない。Noesis と未接続なら何もしない）。"""
    try:
        from app.models_mgmt import node_board

        st = nodes.state(cand.id)
        node_board.emit(cand.node or {}, "task_aborted", {"model": model, "reason": st.busy_reason or ("error" if st.last_error else "retry")})
    except Exception:  # noqa: BLE001 - 知らせの失敗で振り分けを止めない
        return


async def dispatch(request: Request, payload: dict, ordered: list[Candidate], *, confidential: bool, usage: str = ""):
    """候補を順に試す。この機械の番になったら None（呼び出し側が従来の経路へ進む）。全部だめなら 503（クラウドへは逃がさない）。"""
    model = str(payload.get("model") or "")
    queue, woken = list(ordered), set()
    while queue:
        cand = queue.pop(0)
        if cand.node is None:
            _record(model=model, chosen=nodes.LOCAL_ID, confidential=confidential)
            return None
        if cand.model and cand.model != model and queue and nodes.fact_of(cand.node, cand.model).get("vision") is False and _has_images(payload):
            _record(model=model, skipped=cand.id, confidential=confidential, reason=f"{cand.model} は画像を読めない")
            continue
        try:
            sent = {**payload, "model": cand.model} if cand.model else payload      # 用途の割り当てが決めたノードでのモデル名
            if cand.wait or node_only.is_on(model):
                await _wait_for_slot(cand.node, cand.model or model)
            response = await _relay(cand.node, sent, request, usage)
        except _Retry:
            _record(model=model, skipped=cand.id, confidential=confidential)
            # 健康確認の間に眠っていた機械: 割り当てた機械か、ほかに候補が無いときだけ、1 回起こして送り直す
            if cand.id not in woken and not cand.spare and (cand.model or not queue) and nodes.is_wakeable(cand.node):
                woken.add(cand.id)
                await nodes.probe(cand.node)
                if nodes.is_available(cand.node) or (nodes.is_wakeable(cand.node) and await wake_asleep(model, [cand.node], usage, confidential=confidential, need=wake.CHOSEN if cand.model else "")):
                    queue.insert(0, cand)
                    continue
            _announce_abort(cand, cand.model or model)
            continue
        _last_node[model] = cand.id
        nodes.state(cand.id).chosen += 1
        _record(model=model, chosen=cand.id, confidential=confidential)
        if request is not None:
            request.state.node_model = cand.model or model
            request.state.node_chosen = cand.id      # Add-on 用 AI が、どのノードが答えたかを来歴に書くため
        return response
    detail = ("守る資料の仕事を受けられる手元のノードが落ちています（クラウドへは回しません）" if confidential
              else f"モデル {model} を持つノードが全部使えません")
    raise await asyncio.to_thread(_refusal, MachineDown(status_code=503, detail=detail, headers={"Retry-After": "30"}))


def _json_or_none(content: bytes) -> Any:
    try:
        return json.loads(content)
    except ValueError:
        return None


def _abort_reason(chunk: bytes) -> str:
    match = _ABORT_RE.search(chunk)
    if not match:
        return ""
    reason = re.search(rb'"reason"\s*:\s*"([^"]{1,40})"', chunk)
    return reason.group(1).decode("utf-8", "replace") if reason else match.group(1).decode()


def _failed_first(chunk: bytes) -> bool:
    """最初の塊が、ノード側の失敗（5xx）を知らせる error か。頭（200）を返した後に失敗したノードも、次の機械へ振り直す。"""
    line = next((row[5:] for row in chunk.splitlines() if row.startswith(b"data:")), b"")
    body = _json_or_none(line)
    error = body.get("error") if isinstance(body, dict) else None
    return isinstance(error, dict) and isinstance(error.get("code"), int) and error["code"] >= 500


def _error_chunk(reason: str) -> bytes:
    label = {"gaming": "ゲーム中", "aborted": "別の機械との接続が切れました",
             "gone": "答えていた機械が応答しなくなりました（眠ったか、電源か回線が切れました）"}.get(reason, reason)
    body = {"error": {"message": f"中断・{label}", "code": "node_aborted", "reason": reason}}
    return f"data: {json.dumps(body, ensure_ascii=False)}\n\ndata: [DONE]\n\n".encode()


def _client_error_response(node: dict, status: int, body: Any, headers: Any) -> JSONResponse:
    """ノードが返した 4xx を、そのまま（code・message つき）呼び手へ返す。本文（入力）は記録しない。
    429（busy でない）は Retry-After つきの「混んでいる」: ノードの値を引き継ぎ、無ければ 5 秒。数え方の食い違いを後で見られるよう、
    ノードの枠の数と ControlDeck が送っている数を記録に残す。"""
    from app.models_mgmt.runtime_provider import upstream_error_fields

    fields = upstream_error_fields(body)
    out_headers: dict[str, str] = {}
    if status == 429:
        out_headers["Retry-After"] = str((headers.get("retry-after") if hasattr(headers, "get") else None) or "5")
        st = nodes.state(node["id"])
        logger.warning("推論ノード %s が 429（混んでいる）: code=%s 枠=%s 送っている数=%s ノード側の使用中=%s",
                       node["id"], fields.get("code"), nodes.slots_total(node), st.inflight, st.slots_busy_remote)
    else:
        logger.warning("推論ノード %s が %s を返しました: code=%s n_prompt_tokens=%s n_ctx=%s message=%s", node["id"], status,
                       fields.get("code"), fields.get("n_prompt_tokens"), fields.get("n_ctx"), str(fields.get("message") or "")[:200])
    content = body if body is not None else {"error": {"message": "ノードがエラーを返しました", "code": "upstream_busy" if status == 429 else "upstream_error"}}
    return JSONResponse(status_code=status, content=content, headers=out_headers or None)


RELAY_HEADER = "x-control-deck-relay"
_CARRIED = ("x-llm-priority", INTENT_HEADER, "x-control-deck-data-class")      # 手元の機械へそのまま渡す、依頼の名乗り（優先度・会話か一括か・資料の区分）


def is_relayed(request: Any) -> bool:
    """別の機械の AONEXIS から回ってきた依頼か（この機械の中だけで動かす印。名乗っても行き先が狭まるだけなので、確かめずに信じてよい）。"""
    return str((getattr(request, "headers", None) or {}).get(RELAY_HEADER) or "") == "1"


def relay_headers(node: dict, request: Any = None, usage: str = "") -> dict[str, str]:
    """ノードへの中継の見出し。手元の機械（代理か AONEXIS）へは、いつも機密の印を付ける。画面で「外へ出ません」と見せている物なので、
    相手の機械の先の外部モデル（cloud:・RunPod）へ出さないため（代理が付ける印と同じ）。外の機械へは鍵のほかは何も送らない。"""
    headers = nodes.auth_headers(node)
    if not nodes.is_hand(node):
        return {**headers, RELAY_HEADER: "1"} if node.get("instance") else headers      # つないだ AONEXIS どうしは、手元と確かめる前（起動の直後）でも、回り込ませない
    from app.models_mgmt import gateway, usage_placement

    given = getattr(request, "headers", None) or {}
    # 用途は必ず名乗る。noesis は渡さない（相手は、つないだ Noesis の鍵を確かめられずに断る。名乗りが無い背景の要求も Noesis とみなされる）
    usage = usage if usage_placement.valid_usage(usage) and usage != "noesis" else "other"
    return {**headers, **{k: str(given.get(k)) for k in _CARRIED if given.get(k)}, usage_placement.USAGE_HEADER: usage,
            gateway.CONFIDENTIAL_HEADER: "1", RELAY_HEADER: "1"}


async def _relay(node: dict, payload: dict, request: Any = None, usage: str = ""):
    """1 つのノードへ中継する。使えなければ _Retry（クライアントへ何も送る前）。"""
    managed = bool(node.get("provider"))
    try:
        if managed:
            from app.models_mgmt import runpod

            base = runpod.node_base_url(node)
        else:
            base = nodes.base_of(node)
    except ValueError as exc:
        nodes.report_failure(node, str(exc))
        raise _Retry from exc
    url = base + "/chat/completions"
    headers = relay_headers(node, request, usage)
    st = nodes.state(node["id"])
    started = time.monotonic()
    timeout = httpx.Timeout(None if payload.get("stream") else 600, connect=10)
    if managed:
        # 冷えた起動（worker が起きるまで 60〜90 秒以上）は待って流す。待つ上限は設定の cold_start_wait_s（既定 300 秒）
        wait = float(runpod.settings()["cold_start_wait_s"])
        timeout = httpx.Timeout(max(wait, 600.0) if not payload.get("stream") else wait, connect=10)
    client = nodes.http_client(node, base, timeout=timeout)
    st.inflight += 1
    swap_scheduler.arrived(node["id"])
    st.last_used = time.monotonic()
    handed_over = False
    if managed and node.get("pod_id"):
        runpod.touch_pod(str(node["pod_id"]))        # 使われた時刻（idle_stop_min の起点）
    if managed:
        runpod.mark_warming(node, True)          # 最初の応答が来るまで「起動中」と見せる（health の initializing も見る）
    warming = managed
    try:
        if not payload.get("stream"):
            try:
                response = await client.post(url, json=payload, headers=headers)
            except httpx.HTTPError as exc:
                nodes.note_connect_error(node, exc)
                raise _Retry from exc
            body = _json_or_none(response.content)
            if warming:
                runpod.mark_warming(node, False)
                warming = False
            reason = nodes.is_busy_error(response.status_code, body, response.headers)
            if reason and not managed:
                nodes.report_busy(node, reason)
                raise _Retry
            if response.status_code >= 500:
                nodes.report_failure(node, f"HTTP {response.status_code}")
                _refused_by.set(node["id"])
                raise _Retry
            nodes.report_success(node, (time.monotonic() - started) * 1000, response.status_code)
            if 400 <= response.status_code < 500:
                return _client_error_response(node, response.status_code, body, response.headers)
            if body is None:
                raise HTTPException(status_code=502, detail="ノードが JSON でない応答を返しました")
            return JSONResponse(status_code=response.status_code, content=body)
        try:
            upstream = await client.send(client.build_request("POST", url, json=payload, headers=headers), stream=True)
        except httpx.HTTPError as exc:
            nodes.note_connect_error(node, exc)
            raise _Retry from exc
        if upstream.status_code >= 400:
            content = await upstream.aread()
            await upstream.aclose()
            body = _json_or_none(content)
            reason = nodes.is_busy_error(upstream.status_code, body, upstream.headers)
            if reason:
                nodes.report_busy(node, reason)
                raise _Retry
            if upstream.status_code >= 500:
                nodes.report_failure(node, f"HTTP {upstream.status_code}")
                _refused_by.set(node["id"])
                raise _Retry
            nodes.report_success(node, (time.monotonic() - started) * 1000, upstream.status_code)
            return _client_error_response(node, upstream.status_code, body, upstream.headers)
        iterator = upstream.aiter_bytes().__aiter__()
        try:
            first = await iterator.__anext__()          # 最初の 1 塊まではクライアントへ何も送らない（ここまでなら振り直せる）
            while first.startswith(b":") and b"\ndata:" not in first:       # SSE の注釈（待ち・読み込みの進み）は答えではない
                first = await iterator.__anext__()
        except StopAsyncIteration:
            await upstream.aclose()
            nodes.report_busy(node, "aborted")           # 何も返さず閉じた = 中断
            raise _Retry from None
        except httpx.HTTPError as exc:
            await upstream.aclose()
            nodes.report_failure(node, exc.__class__.__name__)
            raise _Retry from exc
        reason = _abort_reason(first)
        if reason:
            await upstream.aclose()
            nodes.report_busy(node, reason)
            raise _Retry
        if _failed_first(first):
            await upstream.aclose()
            nodes.report_failure(node, "答える前に失敗しました")
            raise _Retry
        nodes.report_success(node, (time.monotonic() - started) * 1000)
        handed_over = True
        if warming:
            runpod.mark_warming(node, False)
            warming = False

        async def relay() -> AsyncIterator[bytes]:
            try:
                yield first
                async for chunk in iterator:
                    aborted = _abort_reason(chunk)
                    if aborted:
                        nodes.report_busy(node, aborted)
                        yield _error_chunk(aborted)       # 送り始めた後の中断は再送しない
                        return
                    yield chunk
            except httpx.HTTPError as exc:
                # 送り始めた後に切れた: 再送せず「中断」で終える。使えるときだけのノードは即座に外す。
                if node.get("on_demand"):
                    nodes.report_busy(node, "aborted")
                else:
                    nodes.report_failure(node, exc.__class__.__name__)
                yield _error_chunk("gone" if isinstance(exc, nodes.MachineGone) else "aborted")
            finally:
                await upstream.aclose()
                await client.aclose()
                st.inflight = max(0, st.inflight - 1)

        async def finish() -> None:
            # relay が一度も始まらない（クライアントが先に切れた等）と finally が走らない。二重に呼んでよい
            try:
                await upstream.aclose()
            finally:
                await client.aclose()
                st.inflight = max(0, st.inflight - 1) if not relay_started[0] else st.inflight

        relay_started = [False]
        stream = relay()

        async def tracked() -> AsyncIterator[bytes]:
            relay_started[0] = True
            async for chunk in stream:
                yield chunk

        return StreamingResponse(tracked(), media_type="text/event-stream", background=BackgroundTask(finish))
    finally:
        if warming:
            runpod.mark_warming(node, False)
        if not handed_over:
            st.inflight = max(0, st.inflight - 1)
            await client.aclose()


@dataclass
class RawResult:
    status: int
    content: bytes
    media_type: str


async def _relay_raw(node: dict, path: str, *, json_body: Any = None, data: dict | None = None,
                     files: dict | None = None, check=None) -> RawResult:
    """埋め込み・rerank・音声の 1 回きりの中継（ストリームなし。応答の本文はそのまま返す）。使えなければ _Retry。
    check(RawResult) が False なら（次元が違うなど）その候補は使わない。"""
    managed = bool(node.get("provider"))
    try:
        if managed:
            from app.models_mgmt import runpod

            base = runpod.node_base_url(node)
        else:
            base = nodes.base_of(node)
    except ValueError as exc:
        nodes.report_failure(node, str(exc))
        raise _Retry from exc
    st = nodes.state(node["id"])
    started = time.monotonic()
    client = nodes.http_client(node, base, timeout=httpx.Timeout(600, connect=10))
    st.inflight += 1
    swap_scheduler.arrived(node["id"])
    st.last_used = time.monotonic()
    try:
        try:
            response = await client.post(base + path, headers=relay_headers(node), json=json_body, data=data, files=files)
        except httpx.HTTPError as exc:
            nodes.note_connect_error(node, exc)
            raise _Retry from exc
        body = _json_or_none(response.content) if response.headers.get("content-type", "").startswith("application/json") else None
        reason = nodes.is_busy_error(response.status_code, body, response.headers)
        if reason and not managed:
            nodes.report_busy(node, reason)
            raise _Retry
        if response.status_code >= 500:
            nodes.report_failure(node, f"HTTP {response.status_code}")
            raise _Retry
        result = RawResult(response.status_code, response.content, response.headers.get("content-type", "application/json"))
        if response.status_code < 400 and check is not None and not check(result):
            raise _Retry
        nodes.report_success(node, (time.monotonic() - started) * 1000, response.status_code)
        return result
    finally:
        st.inflight = max(0, st.inflight - 1)
        await client.aclose()


async def dispatch_raw(model: str, ordered: list[Candidate], path: str, *, confidential: bool, **kwargs) -> RawResult | None:
    """dispatch の 1 回きり版。この機械の番になったら None（呼び出し側がこの機械の処理へ進む）。全部だめなら 503。"""
    for cand in ordered:
        if cand.node is None:
            _record(model=model, chosen=nodes.LOCAL_ID, confidential=confidential, path=path)
            return None
        try:
            result = await _relay_raw(cand.node, path, **kwargs)
        except _Retry:
            _record(model=model, skipped=cand.id, confidential=confidential, path=path)
            continue
        nodes.state(cand.id).chosen += 1
        _record(model=model, chosen=cand.id, confidential=confidential, path=path)
        return result
    detail = ("守る資料の仕事を受けられる手元のノードが落ちています（クラウドへは回しません）" if confidential
              else f"モデル {model} を持つノードが全部使えません")
    raise HTTPException(status_code=503, detail=detail, headers={"Retry-After": "30"})


def snapshot() -> dict:
    return {"decisions": decisions(), "sticky": dict(_last_node)}


def reset() -> None:
    _decisions.clear()
    _last_node.clear()
    _waiting.clear()
    _left.clear()
    _stood.clear()
    _answers.clear()
    _lined.clear()
