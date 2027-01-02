"""仕事の配り方の口（/api/v1/placement。約束は docs/distributed-work.md の 1 節）。

`check`・`run` の設定は store.py、`team` は Nexarch の設定と合わせて teams.py、`addon:<id>` は拡張機能の登録（addons/remote・registry）、`llm` は用途の割り当て（usage_placement の「そのほか」＝
用途ごとの指定が無いときの既定）が正本。ここは同じ形に直して見せ、変更を元の設定へ渡すだけで、写しは持たない。
"""
from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.addons import registry, remote
from app.audit import service as audit
from app.commander.teams import TeamError
from app.database import SessionLocal
from app.models import User
from app.models_mgmt import gateway, local_llm, node_wake, node_words, nodes, usage_placement
from app.models_mgmt.nodes import LOCAL_ID
from app.placement import asks, choose, machines, pick, pins, prefs, store, teams, wake
from app.placement.choose import Task
from app.placement.store import KINDS, Setting
from app.security.deps import require_permission, user_permissions
from app.work.units import UNITS_MAX, Needs

router = APIRouter(prefix="/placement", tags=["placement"])
LLM_USAGE = "other"
PLENTY = 64                        # 「たくさんあるとき」を見積もる仕事の数


class PreviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str = Field(max_length=100)
    count: int = Field(default=1, ge=1, le=UNITS_MAX)
    needs: Needs = Needs()


class PrefsBody(BaseModel):
    """渡した設定だけを選ぶ。"""
    model_config = ConfigDict(extra="forbid")

    wake: Literal["auto", "ask", "never"] | None = None
    outside: Literal["never", "ask", "auto"] | None = None


class AnswerBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    yes: bool


def _refuse(message: str, status: int = 422) -> HTTPException:
    return HTTPException(status_code=status, detail=message)


def _choices(rows: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    """機械ごとに、この種類で使えるか（いまの設定に関わらず）。"""
    by = pick.asker()
    refused = choose.choose(rows, [Task()], Setting(), kind=kind, by=by._replace(want="auto" if by.want == "ask" else by.want)).refused          # 聞けば使える機械は、使える
    return [{"machine": row["id"], "ok": row["id"] not in refused, "reason": refused.get(row["id"], "")} for row in rows]


# ---- 種類ごとの見え方 ----

def _stored(kind: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    setting, names = pick.setting_of(kind), {row["id"]: row["name"] for row in rows}
    by = pick.asker()
    one = now = choose.choose(rows, [Task()], setting, kind=kind, by=by)
    if kind != "team":                     # チームは 1 台で動く。コマンドは、数で変わる
        now = choose.choose(rows, [Task()] * PLENTY, setting, kind=kind, by=by)
    why = (one.why if now.machines == one.machines or not one.machines
           else f"仕事が 1 つなら{names[one.machines[0]]}、たくさんあれば{'・'.join(names[machine] for machine in now.machines)}で動かします")
    shown = setting.model_dump(exclude={"unavailable", *(("spread",) if kind == "team" else ())})          # unavailable は AI（llm）だけの欄
    return {"kind": kind, "label": KINDS[kind], "modes": ["auto", "fixed"], "setting": shown, "now": {"machines": now.machines, "why": why, "ask": list(now.ask)},
            "choices": _choices(rows, kind)}


def _addon(addon_id: str, name: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    machine, choices = registry.machine_of(addon_id) or LOCAL_ID, _choices(rows, f"addon:{addon_id}")
    reason = next((row["reason"] for row in choices if row["machine"] == machine), "登録が消えています")
    where = next((row["name"] for row in rows if row["id"] == machine), machine)
    return {"kind": f"addon:{addon_id}", "label": name, "modes": ["fixed"], "setting": {"mode": "fixed", "machines": [machine]},
            "now": {"machines": [] if reason else [machine], "why": reason or f"{where} で動かします"}, "choices": choices}


def _addons(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [_addon(item["id"], str(item.get("name") or item["id"]), rows) for item in registry.list_addons() if item.get("id")]


def _llm_setting(row: dict[str, Any]) -> dict[str, Any]:
    """割り当て（候補の順番と最後の手段）を、配り方の形へ。最後に「この機械」か「今の動き」が付くものは、この機械を最後に並べる。"""
    chain = [item["node"] for item in row["chain"]]
    if not chain and row["last"] == "auto":
        return {"mode": "auto", "machines": []}
    return {"mode": "fixed", "machines": [*dict.fromkeys(chain), *([LOCAL_ID] if row["last"] in ("auto", "local") else [])]}


def _llm_reason(view: dict[str, Any] | None, chosen: bool) -> str:
    if view is None:
        return "登録が消えています"
    if view["status"] in ("asleep", "waking") and (node := nodes.get(view["id"])) is not None:
        answer = wake.ask(node, wake.PERSON, wake.LLM, need=wake.CHOSEN if chosen else "")
        if not answer.ok and answer.code != "ask":
            return node_words.say(view["rest"] or "silent", answer.text)
    elif view["status"] not in ("up", "unknown", "cooldown"):
        return {"busy": "使用中です", "disabled": "登録が無効です"}.get(view["status"], "応答しません")
    return "" if view["models"] else "モデルがありません"


def _llm_here() -> str:
    """この機械で AI を動かせない理由。モデル（この機械の中の、loopback に登録した実行環境の物も）が 1 つも無いとき。"""
    own = local_llm.llm_instances() or [node for node in nodes.list_nodes() if node.get("enabled", True) and node.get("models") and nodes.on_this_machine(node)]
    return "" if own else "AI のモデルが入っていません"


def _llm_auto(views: dict[str, dict[str, Any]], reasons: dict[str, str]) -> list[str]:
    """「自動」で、いま頼むと動く機械。この機械にモデルが無いときの行き先は、ゲートウェイの読み替え（settle_auto）と同じ。"""
    if not reasons[LOCAL_ID]:
        return [LOCAL_ID]
    model = gateway.settle_auto(gateway.AUTO_MODEL)
    return next(([one] for one, view in views.items() if model in view["models"] and one in reasons and not reasons[one]), [])


def _llm(rows: list[dict[str, Any]]) -> dict[str, Any]:
    setting = _llm_setting(usage_placement.resolve(LLM_USAGE))
    kept = store.get("llm")
    setting["unavailable"] = kept.unavailable          # 選んだモデルの機械が使えないとき（node_router.stands_in）
    if setting["mode"] == "auto":          # 決めた機械では、並び順がそのまま使い方になる
        setting["spread"] = "one" if kept.spread == "one" else "auto"
    views = {node["id"]: nodes.view(node) for node in nodes.list_nodes() if not node.get("provider")}
    reasons = {one: _llm_here() if one == LOCAL_ID else _llm_reason(views.get(one), one in setting["machines"]) for one in [*(row["id"] for row in rows), *setting["machines"]]}
    named = [usage["label"] for usage in usage_placement.USAGES if usage["id"] != LLM_USAGE and usage_placement.resolve(usage["id"])["from"] == usage["id"]]
    if setting["mode"] == "auto":
        able = _llm_auto(views, reasons)
        if able != [LOCAL_ID]:
            why = "この機械に AI のモデルが無いので、モデルのある機械で動かします" if able else "いま使える AI のモデルがありません。この機械に入れるか、モデルのある機械を起こしてください"
        else:
            why = "この機械で動かし、埋まっていれば順番を待ちます" if setting["spread"] == "one" else "この機械を先に使い、埋まっていれば、起きていて空いている機械へ回します"
    else:
        able = [one for one in setting["machines"] if not reasons[one]]
        why = "選んだ順に、使える機械で動かします" if able else "選んだ機械が使えません"
    main = nodes.settings()["chat_main_node"]          # 前の設定「チャットの主の機械」。まだ値がある人にだけ見せる（変える口は PUT /inference-nodes/settings のまま）
    return {"kind": "llm", "label": "会話・コード・調査などの AI", "modes": ["auto", "fixed"], "spreads": ["auto", "one"], "unavailables": ["here", "here_api", "refuse"], "setting": setting,
            **({"old_main": main} if main else {}),
            "now": {"machines": able, "why": why + (f"（用途ごとの指定あり: {'・'.join(named)}）" if named else "")},
            "choices": [{"machine": row["id"], "ok": not reasons[row["id"]], "reason": reasons[row["id"]]} for row in rows]}


@router.get("")
async def overview(_user: User = Depends(require_permission("workflows.run"))) -> dict[str, Any]:
    rows = await machines.listing()
    leaders = await teams.with_reasons(rows)
    kinds = await asyncio.to_thread(lambda: [_llm(rows), _stored("team", leaders), _stored("check", rows), _stored("run", rows), *_addons(rows)])
    return {"machines": rows, "kinds": kinds}


@router.post("/preview")
async def preview(body: PreviewBody, _user: User = Depends(require_permission("workflows.run"))) -> dict[str, Any]:
    """いま頼んだらどこへ行くか。何も始めず、寝ている機械も起こさない。"""
    if body.kind.startswith("addon:") or body.kind == "llm":
        rows = await machines.listing()
        shown = await asyncio.to_thread(lambda: _llm(rows) if body.kind == "llm" else next((row for row in _addons(rows) if row["kind"] == body.kind), None))
        if shown is None:
            raise _refuse("その拡張機能は登録されていません", 404)
        return {"machines": shown["now"]["machines"][:1], "spread": "one", "why": shown["now"]["why"], "seconds": None, "ask": [],
                "refused": [{"machine": row["machine"], "reason": row["reason"]} for row in shown["choices"] if not row["ok"]]}
    if body.kind not in KINDS:
        raise _refuse("その種類の仕事はありません", 404)
    choice, _rows = await pick.pick(body.kind, [Task(needs=body.needs)] * (1 if body.kind == "team" else body.count))
    return {"machines": choice.machines, "spread": choice.spread, "why": choice.why, "seconds": round(choice.seconds) if choice.machines else None, "ask": list(choice.ask),
            "refused": [{"machine": machine, "reason": reason} for machine, reason in choice.refused.items()]}


# ---- 変える ----

def _put_llm(setting: Setting) -> None:
    usage = usage_placement.resolve(LLM_USAGE)
    held = {item["node"]: item for item in reversed(usage["chain"])}           # 選んであるモデルと条件は、機械を並べ替えても残す
    order = [one for one in setting.machines if one != LOCAL_ID] if setting.mode == "fixed" else []
    if setting.mode == "fixed" and LOCAL_ID in setting.machines[:-1]:
        raise _refuse("AI では、この機械は最後に並べてください（この機械を先に使うのは「自動」です）")
    last = "auto" if setting.mode == "auto" else "local" if LOCAL_ID in setting.machines else "wait"
    try:
        kept = store.get("llm")
        spread = ("one" if setting.spread == "one" else "auto") if setting.mode == "auto" else kept.spread
        unavailable = setting.unavailable if "unavailable" in setting.model_fields_set else kept.unavailable      # 送られなければ、前の値のまま（前の版の画面）
        if (spread, unavailable) != (kept.spread, kept.unavailable):
            store.put("llm", Setting(spread=spread, unavailable=unavailable))
        usage_placement.set_chain(LLM_USAGE, [held.get(one, {"node": one, "model": "", "when": []}) for one in order], last)
    except usage_placement.PlacementError as exc:
        raise _refuse(str(exc)) from exc


async def _put_addon(addon_id: str, setting: Setting) -> None:
    if setting.mode != "fixed" or len(setting.machines) != 1:
        raise _refuse("拡張機能は、動かす機械を 1 台選んでください")
    machine = setting.machines[0]
    try:
        if machine != LOCAL_ID:
            await remote.use(addon_id, machine)
        elif await asyncio.to_thread(registry.machine_of, addon_id):
            if addon_id not in await asyncio.to_thread(registry.installed_ids):        # 戻す先が無いと、登録ごと消えてしまう
                raise _refuse("この機械には入っていません。借りるのをやめるときは、設定の「仕事の配り方」から行ってください", 409)
            await asyncio.to_thread(registry.return_home, addon_id)
    except remote.RemoteError as exc:
        raise HTTPException(status_code=exc.status, detail={"code": exc.code, "message": str(exc)}) from exc
    except registry.AddonRegistryError as exc:
        raise _refuse(str(exc), 409) from exc


def _known(setting: Setting) -> None:
    known = {LOCAL_ID, *(node["id"] for node in nodes.list_nodes() if not node.get("provider"))}
    if missing := [one for one in setting.machines if one not in known]:
        raise _refuse(f"登録されていない機械です: {missing[0][:64]}")


# ---- まかせ方（prefs.py）・自分で決めた物（pins.py）・聞いてから（asks.py） ----

@router.get("/prefs")
def get_prefs(_user: User = Depends(require_permission("workflows.run"))) -> dict[str, Any]:
    return prefs.view()


@router.put("/prefs")
def put_prefs(body: PrefsBody, request: Request, user: User = Depends(require_permission("settings.manage"))) -> dict[str, Any]:
    try:
        shown = prefs.choose(wake=body.wake, outside=body.outside)
    except prefs.PrefError as exc:
        raise HTTPException(status_code=422, detail={"code": "prefs_refused", "message": str(exc), "where": exc.where}) from exc
    _record("placement.prefs", "prefs", body.model_dump(exclude_none=True), user, request)
    return shown


@router.get("/pins")
def get_pins(_user: User = Depends(require_permission("settings.manage"))) -> dict[str, Any]:
    return {"pins": pins.listing()}


def _manages(user: User) -> bool:
    return "settings.manage" in user_permissions(user)


@router.get("/asks")
def get_asks(user: User = Depends(require_permission("workflows.run"))) -> dict[str, Any]:
    """この人の頼みの問いと、この人が答えてよい問い（答えられない物は answerable = false。だれの頼みか分からない物と、設定を越えて起こす物に答えられるのは、管理者だけ）。"""
    return {"asks": asks.listing(user.id, manager=_manages(user))}


@router.post("/asks/{ask_id}")
async def answer_ask(ask_id: str, body: AnswerBody, request: Request, user: User = Depends(require_permission("workflows.run"))) -> dict[str, Any]:
    """はい = 起こし始める（待たない）か、その 1 回の送信を通す。頼み直すのは画面の側。いいえ = 消して、しばらく起こさない。"""
    gone = _refuse("その問いは、もうありません（期限が切れたか、答え終わっています）", 404)
    found, may = asks.find(ask_id, user.id, manager=_manages(user))
    if found is None:
        raise gone
    if not may:
        raise _refuse(f"{found.name}: 答えられるのは、{asks.WHO}です", 403)
    node = await asyncio.to_thread(nodes.get, found.target) if body.yes and found.what == "wake" else None
    if body.yes and found.what == "wake":
        if node is None:
            raise _refuse("その機械の登録が消えています", 404)
        now = await asyncio.to_thread(lambda: wake.ask(node, wake.PERSON, need=found.need))          # 聞いた後に、設定・回数・ゲームの決まりが変わったかもしれない
        if not now.ok and not now.ask:
            raise _refuse(f"{node['name']}: {now.text}", 409)
        if now.code not in ("", "ask") and not _manages(user):
            raise _refuse(f"{node['name']}: {now.text}。起こせるのは、{asks.WHO}です", 403)
    if not asks.close(found, body.yes):
        raise gone
    if node is not None:
        node_wake.start(node, why=found.need)
    elif body.yes:
        asks.let(found)
    await asyncio.to_thread(_record, f"placement.ask.{found.what}", found.target, {"yes": body.yes, "by": found.by}, user, request)
    return {"ok": body.yes, "what": found.what, "target": found.target}


@router.put("/{kind}")
async def change(kind: str, body: Setting, request: Request, user: User = Depends(require_permission("settings.manage"))) -> dict[str, Any]:
    """配り方を変える。`addon:<id>` と `llm` は、元の設定へ渡す。答えは、変えた後の GET と同じ。"""
    await asyncio.to_thread(_known, body)
    if kind.startswith("addon:"):
        if kind.removeprefix("addon:") not in {item["id"] for item in await asyncio.to_thread(registry.list_addons)}:
            raise _refuse("その拡張機能は登録されていません", 404)
        await _put_addon(kind.removeprefix("addon:"), body)
    elif kind == "llm":
        await asyncio.to_thread(_put_llm, body)
    elif kind == "team":
        try:
            await asyncio.to_thread(teams.change, body)
        except TeamError as exc:
            raise _refuse(str(exc), exc.status_code) from exc
    elif kind in KINDS:
        await asyncio.to_thread(store.put, kind, body)
    else:
        raise _refuse("その種類の仕事はありません", 404)
    await asyncio.to_thread(_record, "placement.change", kind, body.model_dump(), user, request)
    return await overview(user)


def _record(action: str, target: str, values: dict[str, Any], user: User, request: Request) -> None:
    with SessionLocal() as db:
        audit.record(db, action, user=user, resource_type="placement", resource_id=target, request=request, metadata=values)
