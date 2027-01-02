"""AI の早見表: どの作業が、どの機械・どのモデルで動くか（GET /api/v1/models/ai-map。docs/design-ai-map.md 5）。

今ある設定を読んで並べるだけ。「いま頼むと動く物」は、本番の選び方（ゲートウェイの振り分け node_router.destination・OpenCode の役・Nexarch の担い手）に
聞き、ここでは決めない。モデルを起動せず、寝ている機械を起こさず、外へも聞きに行かない。鍵・メール・宛先は入れない（アカウントは画面で付けた呼び名だけ）。
ファイルと DB を読むので、イベントループの外で呼ぶ。
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from app.models_mgmt import nodes
from app.models_mgmt.nodes import LOCAL_ID
from app.placement import prefs, wake

logger = logging.getLogger("control_deck.models_mgmt.ai_map")

AUTO = "auto"
UNREAD = "設定を読めませんでした"
NO_MOOD = {"rest": "", "rest_text": "", "seen_at": None, "wake_s": None}      # 応答しない機械の様子（nodes.mood）の、機械でない物と、この機械の値
# 用途（usage_placement）→ それを見せる行。「従う」の先を引くのに使う
ROWS = {"assistant": "assistant", "opencode": "opencode", "subagent": "opencode:child", "nexarch": "nexarch", "noesis": "noesis", "news": "news", "research": "research",
        "addon": "addons", "workflow": "workflow", "other": "gateway"}
# 変える面（frontend/src/features/settings/registry.ts の面の id → 場所の名前。tests/test_ai_map.py が食い違いを落とす）
FACES = {"aitasks": "AI の使い方 › 入り切り", "usage": "AI の使い方 › チャットと記憶", "research": "AI の使い方 › 調査", "library": "AI の使い方 › 資料", "dev": "AI の使い方 › 開発",
         "team": "AI の使い方 › AI チーム", "models": "AI を動かす場所 › この機械", "placement": "まかせ方 › くわしく › 仕事の配り方", "runpod": "AI を動かす場所 › 外部の GPU",
         "cloud": "AI を動かす場所 › クラウドの AI", "news": "ニュースと Noesis", "extensions": "機能と拡張 › 拡張機能"}
CLI_NAMES = {"claude": "Claude Code", "codex": "Codex", "gemini": "Gemini CLI"}
THINK = {"off": "考えない", "low": "低", "medium": "中", "high": "高", "xhigh": "最高", "minimal": "最小", "max": "最大"}
TIERS = {"explore": "調べる", "implement": "実装", "review": "評価", "hard": "難所", "prove": "証明"}          # 組み込みの役の呼び名（LeaderTimeline.tsx の TIER_LABEL と同じ）
ENGINES = {"haas": "Haas（日本語）", "haas-v15": "Haas v1.5（日本語）", "parakeet-en": "Parakeet（英語）", "auto-ja-en": "日英を自動で聞き分け", "whisper": "Whisper",
           "supertonic-3": "Supertonic 3", "irodori-mf": "Irodori（GPU）", "irodori-cpu": "Irodori（CPU）"}


@dataclass
class Aim:
    """1 つの頼みの行き先。usable はいま動くか（まだ確かめていなければ None）。kind は困っている種類（空なら困っていない）、said はその 1 文。"""
    model: str | None = None
    place: str | None = None
    reason: str = ""
    usable: bool | None = True
    kind: str = ""
    said: str = ""
    details: tuple[tuple[str, str], ...] = ()

    def now(self) -> dict[str, Any] | None:
        return {"model": self.model, "place": self.place, "reason": self.reason, "ok": self.usable} if self.model or self.place or self.reason else None

    def warn(self) -> dict[str, str] | None:
        return {"kind": self.kind, "text": self.said} if self.kind else None


def edit(face: str, anchor: str | None = None, query: str = "") -> dict[str, Any]:
    return {"to": f"/settings/{face}{query}", "anchor": anchor, "where": FACES[face]}


def _row(ident: str, label: str, to: dict[str, Any], *, expert: bool = False, enabled: bool | None = None, mode: str = AUTO, inherit: str | None = None, chosen: dict | None = None,
         now: dict | None = None, fallback: Iterable[dict] = (), details: Iterable[tuple[str, str]] = (), outside: str = "never", limit: str | None = None, warn: dict | None = None,
         rows: list[dict] | None = None) -> dict[str, Any]:
    if now is not None:          # 動くかを言わない行は、困りごとが無いか、代わりのモデルがあれば動く
        now = {"ok": warn is None or now["model"] is not None, **now}
    out = {"id": ident, "label": label, "expert": expert, "enabled": enabled, "mode": None if rows else "inherit" if inherit else mode, "inherit_from": None if rows else inherit,
           "chosen": chosen, "now": now, "fallback": list(fallback), "details": [{"label": name, "value": value} for name, value in details if value], "outside": outside,
           "limit": limit, "edit": to, "warn": warn}
    return {**out, "rows": rows} if rows else out


def _try(build: Callable[[], Any], what: str, default: Any = None, unread: list[str] | None = None) -> Any:
    """1 つ読めなくても、ほかは見せる。unread には、読めなかった物の名前を足す。"""
    try:
        return build()
    except Exception:  # noqa: BLE001
        logger.warning("早見表で読めない物があります: %s", what, exc_info=True)
        if unread is not None and what not in unread:
            unread.append(what)
        return default


def _broken(ident: str, label: str, to: dict[str, Any], *, expert: bool = False) -> dict[str, Any]:
    """読めなかった行。黙って消さず、読めなかったと書く。"""
    return {**_row(ident, label, to, expert=expert, warn={"kind": "other", "text": UNREAD}), "error": UNREAD}


def _safe(ident: str, label: str, to: dict[str, Any], build: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    return _try(build, ident) or _broken(ident, label, to)


def _size(tokens: int | None) -> str:
    return f"{round(tokens / 1000)}K" if tokens else ""


class _Look:
    """1 回分の控え（同じ設定を何度も読まない）。"""

    def __init__(self) -> None:
        from app.home import machines
        from app.integrations.opencode import zen
        from app.models_mgmt import cloud, gateway, llm_tasks, local_llm, runpod
        from app.workflows.router import _auto_target, _model_labels

        self.unread: list[str] = []

        def held(build: Callable[[], Any], what: str, default: Any) -> Any:
            return _try(build, what, default, self.unread)

        self.labels = held(_model_labels, "モデルの名前", {})
        self.auto = held(lambda: _auto_target(self.labels), "自動で選ぶモデル", None)
        self.local = held(lambda: {str(item["alias"]): item for item in local_llm.list_instances() if item.get("alias")}, "この機械のモデル", {})
        self.base = gateway.base_url()
        self.tasks = held(llm_tasks.view, "AI の作業の入り切り", {"paused": False, "usages": []})
        self.clouds = {one["id"]: one for one in held(lambda: cloud.status()["providers"], "クラウドの AI", [])}
        self.runpod = held(runpod.settings, "外部の GPU", {"key_set": False, "daily_limit_usd": 0, "auto_enabled": False, "idle_stop_min": 0})
        self.runpod_stop = held(runpod.block_reason, "外部の GPU", UNREAD)
        self.zen = held(zen.configured, "OpenCode Zen", False)
        parts = held(machines.roles, "機械の役", {})
        self.machines = {LOCAL_ID: {"id": LOCAL_ID, "name": machines.name_here(), "type": "machine", "role": parts.get(LOCAL_ID, "command"), "state": "ready", "note": "", "can_wake": False, **NO_MOOD}}
        self.playing: set[str] = set()            # ゲーム・配信で空けている機械。終われば戻るので、困りごとに数えない
        self.unsure: set[str] = set()             # 起動の直後で、健康確認がまだの機械
        for node in held(machines.others, "登録した機械", []):
            said = held(lambda node=node: machines.brief(node), f"機械 {node['name']}", {"state": "unreachable", "reason": UNREAD, "can_wake": False, **NO_MOOD})
            if said["state"] == "gaming":
                self.playing.add(node["id"])
            elif node.get("enabled", True) and nodes.state(node["id"]).healthy is None and not nodes.state(node["id"]).busy:
                self.unsure.add(node["id"])
            self.machines[node["id"]] = {"id": node["id"], "name": node["name"], "type": "machine", "role": parts.get(node["id"], "node"), "can_wake": said["can_wake"], "note": said["reason"], **{key: said[key] for key in NO_MOOD},
                                         "state": {"ready": "ready", "working": "ready", "asleep": "asleep", "waking": "asleep", "off": "off"}.get(said["state"], "unreachable")}
        self.clis: dict[str, bool] = {}
        self._seen: dict[tuple[str, str, bool, bool], Any] = {}

    def has_cli(self, cli: str) -> bool:
        """この CLI が入っているか（OpenCode は確かめるたびに版を聞くプロセスを起こすので、1 回の表で 1 度だけ）。"""
        from app.commander import accounts

        if cli not in self.clis:
            self.clis[cli] = cli in accounts.CLIS and accounts.is_installed(accounts.CLIS[cli])
        return self.clis[cli]

    # ---- 名前

    def name(self, model: str | None) -> str | None:
        from app.integrations.opencode import model_choice
        from app.models_mgmt import cloud

        model = str(model or "").removeprefix("controldeck/")
        if model in ("", AUTO):
            return None
        return model.removeprefix(cloud.PREFIX).partition("/")[2] if cloud.is_cloud_model(model) else model_choice.label_of(model, self.labels)

    def machine(self, ident: str) -> str:
        return self.machines.get(ident, {}).get("name") or "選んだ機械"

    def trouble(self, ident: str) -> str:
        """使えない機械の、困りごとの種類（ゲーム中は空）。"""
        return "" if ident in self.playing else "asleep" if self.machines.get(ident, {}).get("state") == "asleep" else "unreachable"

    def runs(self, ident: str) -> bool | None:
        """この機械が、いま使えるか（まだ確かめていなければ None）。"""
        return None if ident in self.unsure else self.machines.get(ident, {}).get("state") == "ready"

    def place_name(self, ident: str | None) -> str:
        return self.machines.get(ident or "", {}).get("name") or self.clouds.get(ident or "", {}).get("name") or {"zen": "OpenCode Zen", "runpod": "RunPod"}.get(ident or "", "")

    def only_playing(self, model: str | None) -> bool:
        """このモデルを持つ機械が、どれもゲーム中か。"""
        holders = [node["id"] for node in nodes.nodes_serving(str(model or "").removeprefix("controldeck/"))]
        return bool(holders) and self.playing.issuperset(holders)

    def because(self, ident: str) -> str:
        why = str(self.machines[ident]["note"]).removesuffix("です") if ident in self.playing else ""
        return f"{self.machine(ident)} が{why}なので" if why else f"{self.machine(ident)} が使えないので"

    def place_of(self, node: dict[str, Any]) -> str:
        return "runpod" if node.get("provider") else LOCAL_ID if nodes.on_this_machine(node) else node["id"]

    def spot(self, ident: str) -> str:
        node = nodes.get(ident)
        return self.place_of(node) if node else ident

    # ---- 行き先

    def aim(self, model: str | None, usage: str, caller: str = "", background: bool = False) -> Aim:
        """このモデル（空・auto は自動）を、この用途で頼むと、どこの何で動くか。background は、人の待っていない頼み。"""
        from app.security import caller_tier

        name = str(model or AUTO).removeprefix("controldeck/")
        kind = caller_tier.outside_model(name)
        if kind == "cloud":
            return self._cloud(name, caller)
        if kind == "zen":
            return Aim(self.name(name), "zen") if self.zen else Aim(None, "zen", "OpenCode Zen の鍵がありません", False, "no_key", "OpenCode Zen の鍵がありません")
        if kind == "runpod":
            stop = self.runpod_stop
            return Aim(None, "runpod", stop, False, "other" if self.runpod["key_set"] else "no_key", stop) if stop else Aim(self.name(name), "runpod")
        return self._hand(name, usage, caller, background)

    def _cloud(self, name: str, caller: str) -> Aim:
        from app.models_mgmt import cloud

        provider = name.removeprefix(cloud.PREFIX).partition("/")[0]
        try:
            target = cloud.resolve(name, caller=caller)
        except cloud.CloudError as exc:          # 送ってよいか・有効か・上限に達したかは、送るときと同じ関所が答える
            return Aim(None, provider, str(exc), False, "other" if self.clouds.get(provider, {}).get("configured") else "no_key", str(exc))
        return Aim(self.name(name), provider, details=(("文脈", _size(cloud.context_length(target.provider, target.model))),))

    def seen(self, name: str, usage: str, background: bool, api: bool) -> Any:
        """本番の振り分けの答え（node_router.look）。同じ頼みは 1 回だけ聞く。"""
        from app.models_mgmt import node_router

        key = (name, usage, background, api)
        if key not in self._seen:
            self._seen[key] = node_router.look(name, usage, background=background, api=api)
        return self._seen[key]

    def _hand(self, name: str, usage: str, caller: str, background: bool) -> Aim:
        """手元（この機械と、登録した機械）で動くとき。だれが受けるかは本番の答えのまま。ここで作るのは、そうなる理由の言葉だけ。"""
        from app.models_mgmt import local_llm, node_router, usage_placement

        seen, placed = self.seen(name, usage, background, caller == "api"), usage_placement.resolve(usage)
        item = placed["chain"][0] if placed["chain"] else None
        want = node_router.owner(name) or (nodes.get(item["node"]) if item else None)          # 選んだ機械
        kind = said = why = ""
        if want is not None and (seen.node is None or seen.node["id"] != want["id"]):
            kind, said, why = self._missed(want, item if item and item["node"] == want["id"] else None, background or usage in node_router.BACKGROUND_USAGES)
        elif want is None and item is not None and seen.node is None:
            kind, said, why = "unreachable", "選んだ機械の登録がありません", "選んだ機械の登録がないので"
        if seen.how == "refuse":
            if not why:
                said = "使えるモデルがありません" if name == AUTO else f"{self.name(name)} がありません"
                return Aim(None, LOCAL_ID, said, False, "no_model", said)
            then = {"wait": "使えるようになるまで待ちます", "refuse": "使えない間は断ります"}.get(placed["last"] if item else "", "次の回に回します" if background or usage in node_router.BACKGROUND_USAGES else "答えられません")
            return Aim(None, self.place_of(want) if want else LOCAL_ID, f"{why}、{then}", False, kind, said)
        if seen.node is None:
            aim = self._here(seen.model)
            if why:
                aim.reason = f"{why}、この機械が代わりに答えます" if seen.how == "stand" else f"{why}、この機械で動きます"
            elif name != AUTO and seen.model != name and not local_llm.answers_to(self.local.get(seen.model) or {}, name):          # 名指しの無いモデルは、ゲートウェイが既定のモデルで答える
                kind, said = "no_model", f"{self.name(name)} がありません"
                aim.reason = f"{said}。この機械の既定のモデルで動きます"
            aim.kind, aim.said = kind, said
            return aim
        place = self.place_of(seen.node)
        who = self.machine(place)
        sure = bool(seen.node.get("provider")) or nodes.state(seen.node["id"]).healthy is not None
        if seen.how == "wake":
            reason = f"{who}: {wake.note(seen.node)}"
        elif why:
            reason = f"{why}、{who} が代わりに答えます" if seen.how == "stand" else f"{why}、次の候補です"
        elif name == AUTO and item is None:
            mine = self.local.get((self.auto or {}).get("alias") or "")
            reason = "この機械に使えるモデルが無いので、ほかの機械で動きます" if mine is None else f"この機械は{'埋まっている' if mine.get('loaded') else 'まだ読み込んでいない'}ので、空いている {who} で動きます"
        else:
            reason = ""
        if not sure:
            reason = f"{reason}（{who} は、まだ確かめていません）" if reason else f"{who} は、まだ確かめていません"
        return Aim(self.name(seen.model), place, reason, True if sure else None, kind, said, self._far(seen.node, seen.model))

    def _missed(self, want: dict[str, Any], item: dict[str, Any] | None, background: bool) -> tuple[str, str, str]:
        """選んだ機械が受けない訳: (困りごとの種類, その 1 文, 「…ので」)。ゲーム中・条件に合わない・まだ確かめていないは、困りごとに数えない。"""
        from app.models_mgmt import machine_ledger

        ident, who, owned = want["id"], self.machine(want["id"]), want.get("models") or []
        state = self.machines.get(ident, {})
        said = f"{who}：{state.get('note') or '使えません'}"
        if item and item["model"] and owned and item["model"] not in owned:          # 起きても・ゲームが終わっても使えない
            return "no_model", f"{who} に、選んだモデルがありません", f"{who} に選んだモデルがないので"
        if ident in self.playing:
            return "", said, self.because(ident)
        if ident in self.unsure:
            return "", f"{who}：まだ確かめていません", f"{who} をまだ確かめていないので"
        if state.get("state") == "ready":
            if item and item["when"]:
                when = "・".join(machine_ledger.CONDITIONS[one][0] for one in item["when"])
                return "", f"{who} は、選んだ条件（{when}）に合っていません", f"{who} が条件（{when}）に合わないので"
            return "other", said, f"{who} を使えないので"
        if background and state.get("state") == "asleep":
            return "asleep", said, f"{who} は応答がなく、人の待っていない仕事では起こさないので"
        return self.trouble(ident), said, self.because(ident)

    def _here(self, alias: str) -> Aim:
        """この機械で、このモデルが動くとき。"""
        from app.models_mgmt import compaction, parallel_slots, thinking

        item = self.local.get(alias)
        if item is None:
            return Aim(self.name(alias), LOCAL_ID)
        spec = thinking.spec(item.get("think"), item.get("think_budget_tokens"))
        return Aim(self.name(alias), LOCAL_ID, "" if item.get("loaded") else "頼むと読み込みます", details=(
            ("考えるレベル", "" if spec.mode == AUTO else f"{spec.budget_tokens:,} トークンまで" if spec.mode == "custom" else THINK.get(spec.mode, spec.mode)),
            ("文脈", _size(compaction.window_of(item))), ("並列", str(parallel_slots.slots_of(item)))))

    def _far(self, node: dict[str, Any], model: str) -> tuple[tuple[str, str], ...]:
        return (("文脈", _size(int(nodes.fact_of(node, model).get("ctx") or 0))), ("並列", str(nodes.slots_total(node))))

    # ---- 用途 1 つの行

    def usage(self, ident: str) -> dict[str, Any]:
        return next((one for one in self.tasks["usages"] if one["id"] == ident), {"enabled": True, "expert": False, "tasks": []})

    def line(self, ident: str, label: str, usage: str, to: dict[str, Any] | None = None, *, model: str = "", caller: str = "", switch: bool = True, inherit: str | None = None,
             background: bool = False, **more: Any) -> dict[str, Any]:
        """用途の割り当て（usage_placement）と、指定したモデルから 1 行を作る。inherit はモデルの従う先（無ければ、割り当ての親から決める）。"""
        from app.models_mgmt import llm_tasks, usage_placement
        from app.security import caller_tier

        placed, line = usage_placement.resolve(usage), usage_placement.lineage(usage)
        named = "" if str(model or AUTO) == AUTO else model
        aim, own = self.aim(model, usage, caller, background), not inherit and placed["from"] == usage and placed["mode"] != AUTO
        above = placed["from"] if placed["from"] and placed["from"] != usage else next((one for one in line[1:] if one != "other"), "")
        follows = None if named or own else inherit or ROWS.get(above)
        follows = None if follows == ident else follows
        chain = [] if named and caller_tier.outside_model(named.removeprefix("controldeck/")) else placed["chain"]
        where = (self.spot(chain[0]["node"]) if chain else LOCAL_ID if placed["last"] == "local" else None) if own else None
        chosen = {"model": self.name(named or (chain[0]["model"] if own and chain else "")), "place": where or (aim.place if named else None)} if named or own else None
        off = llm_tasks.off_reason(usage) if switch else ""
        told = follows and (not background or self.aim(model, usage, caller).kind)          # 人が待つときは動くのに、待たないときだけ動かないなら、この行が言う
        warn = {"kind": "off", "text": off.partition("（")[0]} if off else None if told else aim.warn()          # 従っている行の困りごとは、従う先の行に 1 回だけ出す
        outside = bool(caller_tier.outside_model(named.removeprefix("controldeck/"))) if named else False
        return _row(ident, label, to or edit("placement", f"[data-usage-row='{usage.partition(':')[0]}']"), **{
            "enabled": not off if switch else None, "mode": "fixed" if named or own else AUTO, "inherit": follows, "chosen": chosen, "now": aim.now(), "fallback": self._next(named, usage, chain, placed["last"], aim, background),
            "details": aim.details, "outside": "always" if outside else self.may_leave(caller), "limit": self.limit(aim.place), "warn": warn, **more})

    def _next(self, named: str, usage: str, chain: list[dict[str, Any]], last: str, aim: Aim, background: bool) -> list[dict[str, Any]]:
        """いま動く物がだめなときの、次の候補。割り当てがあればその順、「自動」なら、この機械が埋まっているときに回る先（auto_spread）。"""
        from app.models_mgmt import auto_spread, node_router

        out, quiet = [], background or usage in node_router.BACKGROUND_USAGES
        for item in chain:
            node = nodes.get(item["node"])
            if node is not None:
                unsure = not node.get("provider") and nodes.state(node["id"]).healthy is None
                ready = None if unsure else node_router.takes(item, named or AUTO, usage, background=quiet)
                out.append({"model": self.name(item["model"]), "place": self.place_of(node), "usable": ready})
        here = next((at for at, one in enumerate(out) if one["place"] == aim.place), None)
        out = out[here + 1:] if here is not None else []
        if not named and not chain and aim.place in self.machines and aim.model:
            for node, model in auto_spread.helpers(AUTO, usage):
                if node["id"] != aim.place:
                    sure = nodes.state(node["id"]).healthy is not None          # まだ一度も確かめていない機械は、分からない
                    out.append({"model": self.name(model) if sure else None, "place": node["id"], "usable": model is not None if sure else None})
        away = bool(named) and node_router.owner(named) is not None          # ほかの機械にしか無いモデルの名指し。この機械は、代わりに答える決まりのときだけ
        if last in (AUTO, "local") and aim.place not in (None, LOCAL_ID) and aim.place in self.machines and (not away or not quiet and node_router.stands_in(usage)):
            out.append({"model": (self.auto or {}).get("name") or None, "place": LOCAL_ID, "usable": self.auto is not None and (self.auto.get("alias") in self.local)})
        return out

    def may_leave(self, caller: str) -> str:
        from app.models_mgmt import cloud

        return "allowed" if caller and cloud.models_for(caller) else "never"

    def limit(self, place: str | None) -> str | None:
        if place == "runpod":
            return f"1 日 {self.runpod['daily_limit_usd']:g} ドル" if self.runpod["daily_limit_usd"] else None
        budget = self.clouds.get(place or "", {}).get("monthly_budget_usd") or 0
        return f"月 {budget:g} ドル" if budget else None

    # ---- 場所

    def places(self, groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """機械は全部。外の場所は、使う設定のある物と、行に出てくる物だけ。"""
        from app.commander import accounts

        seen = {spot["place"] for row in flat(groups) for spot in (row["chosen"], row["now"], *row["fallback"]) if spot and spot["place"]}
        out = [*self.machines.values()]
        for ident, one in self.clouds.items():
            if one["configured"] or ident in seen:
                state = "no_key" if not one["configured"] else "ready" if one["enabled"] else "off"
                out.append(_place(ident, one["name"], "cloud", state, {"no_key": "鍵がありません", "off": "使わない設定です"}.get(state, "")))
        if self.zen or "zen" in seen:
            out.append(_place("zen", "OpenCode Zen", "cloud", "ready" if self.zen else "no_key", "" if self.zen else "鍵がありません"))
        for cli, name in CLI_NAMES.items():
            installed = _try(lambda cli=cli: self.has_cli(cli), name, False, self.unread)
            if installed or cli in seen:
                ready = _try(lambda cli=cli: any(accounts.can_open(cli, one) for one in _accounts(cli)), name, False, self.unread) if installed else False
                out.append(_place(cli, name, "cli", "ready" if ready else "login" if installed else "off", "" if ready else "ログインが要ります" if installed else "入っていません"))
        if self.runpod["key_set"] or "runpod" in seen:
            state = "no_key" if not self.runpod["key_set"] else "off" if self.runpod_stop else "ready"
            out.append(_place("runpod", "RunPod", "gpu_cloud", state, self.runpod_stop))
        return out


def _place(ident: str, name: str, kind: str, state: str, note: str) -> dict[str, Any]:
    return {"id": ident, "name": name, "type": kind, "role": None, "state": state, "note": note, "can_wake": False, **NO_MOOD}


def _accounts(cli: str) -> list[str]:
    """この CLI のアカウント（既定と、足した物）。ログインの中身は読まない。"""
    from app.commander import accounts

    root = accounts.accounts_root() / cli
    return [accounts.DEFAULT_ACCOUNT, *(sorted(one.name for one in root.iterdir() if one.is_dir() and accounts.ACCOUNT_NAME_RE.fullmatch(one.name)) if root.is_dir() else ())]


def _account_name(cli: str, account: str) -> str:
    """画面で付けた呼び名。付けていなければ番号（フォルダの名前は、人の名前のことがあるので出さない）。"""
    from app.commander import accounts

    said = accounts.account_label(cli, account)
    if said and not accounts.EMAIL_RE.search(said):
        return said
    names = _accounts(cli)
    return "既定" if account == accounts.DEFAULT_ACCOUNT else f"アカウント {names.index(account) + 1}" if account in names else "消えたアカウント"


def flat(groups: list[dict[str, Any]]) -> Iterable[dict[str, Any]]:
    for group in groups:
        for row in group["rows"]:
            yield row
            yield from row.get("rows") or ()


# ---------------------------------------------------------------- 会話と開発


def _talk(look: _Look) -> list[dict[str, Any]]:
    from app.commander import accounts

    rows = [_safe("assistant", "AI アシスタントの会話", edit("placement"), lambda: look.line("assistant", "AI アシスタントの会話", "assistant", caller="assistant")),
            _safe("titles", "題名・要約・長い会話の圧縮", edit("usage"), lambda: _titles(look)), _safe("vision", "会話の画像を読む", edit("models"), lambda: _eyes(look)),
            _safe("asr", "音声の聞き取り", edit("models"), _ears), _safe("tts", "読み上げ", edit("models"), _voice)]
    if _try(lambda: look.has_cli("opencode"), "OpenCode", False, look.unread):
        rows.append(_safe("opencode", "OpenCode", edit("dev"), lambda: _opencode(look)))
    return rows + [_safe(f"cli:{cli}", CLI_NAMES[cli], edit("team"), lambda cli=cli: _cli(look, cli)) for cli in ("claude", "codex", "gemini") if _try(lambda cli=cli: look.has_cli(cli), CLI_NAMES[cli], False, look.unread)]


def _titles(look: _Look) -> dict[str, Any]:
    """題・要約・圧縮は、その会話で動いたモデルが行う。"""
    from app.models_mgmt import compaction

    aim = look.aim(AUTO, "assistant", "assistant")
    item = look.local.get((look.auto or {}).get("alias") or "") if aim.place == LOCAL_ID else None
    at = compaction.describe(compaction.window_of(item))["percent"] if item and compaction.window_of(item) else None
    return _row("titles", "題名・要約・長い会話の圧縮", edit("usage"), inherit="assistant", now=aim.now(), details=[("圧縮", f"文脈の {at}% から" if at else "")], outside=look.may_leave("assistant"))


def _eyes(look: _Look) -> dict[str, Any]:
    from app.models_mgmt import gateway

    aim = look.aim(AUTO, "assistant", "assistant")
    sees = gateway.target_sees_images(look.base, AUTO, "assistant")[0] if aim.model else None
    said = "いまのモデルは画像を読めません。会話で、画像を読めるモデルを選んでください"
    warn = {"kind": "no_model", "text": said} if sees is False else None
    now = {"model": None, "place": aim.place, "reason": said} if warn else aim.now()
    return _row("vision", "会話の画像を読む", edit("models", "[data-testid='llm-common']"), inherit="assistant", now=now, outside=look.may_leave("assistant"), warn=warn)


def _ears() -> dict[str, Any]:
    """聞き取り。選んだエンジンが入っていなければ、入っている控えで動く（asr.engine_order）。"""
    from app.speech import settings as speech
    from app.workflows import asr

    chosen, order = str(speech.load()["asr"]), asr.engine_order()
    missing = "聞き取りのモデルが入っていません"
    names = {one: ENGINES.get(one, one) for one in (chosen, *order)}
    now = {"model": names[order[0]], "place": LOCAL_ID, "reason": "" if order[0] == chosen else f"{names[chosen]} が入っていないので、控えで聞き取ります"} if order else {"model": None, "place": LOCAL_ID, "reason": missing}
    return _row("asr", "音声の聞き取り", edit("models"), mode="fixed", chosen={"model": names[chosen], "place": LOCAL_ID}, now=now,
                fallback=[{"model": names[one], "place": LOCAL_ID, "usable": True} for one in order[1:]],
                warn={"kind": "no_model", "text": missing if not order else f"{names[chosen]} が入っていません"} if not order or order[0] != chosen else None)


def _voice() -> dict[str, Any]:
    from app.speech import irodori, irodori_native, supertonic
    from app.speech import settings as speech

    chosen = str(speech.load()["tts"])
    name = ENGINES.get(chosen, chosen)
    ready = next((one.ready() for one in (supertonic, irodori, irodori_native) if one.ENGINE_ID == chosen), False)
    said = f"{name} が入っていません"
    return _row("tts", "読み上げ", edit("models"), mode="fixed", chosen={"model": name, "place": LOCAL_ID}, now={"model": name, "place": LOCAL_ID, "reason": ""} if ready else
                {"model": None, "place": LOCAL_ID, "reason": said}, warn=None if ready else {"kind": "no_model", "text": said})


def _opencode(look: _Look) -> dict[str, Any]:
    from app.integrations.opencode import child_models, model_choice, provider, roles

    settings = provider.get_settings()
    picked = model_choice.default_model()
    choice = model_choice.resolve_code_model("", explicit=False, secret=False, zen_ok=look.zen, llm_ok=True)
    session = model_choice.model_of(choice.ref) or str(settings.get("model") or AUTO)
    solved, stored = provider.role_resolution(settings, session), settings.get("roles") or {}
    dev = edit("dev", "#dev-roles")
    lines = []
    for role in roles.ROLES:
        model, asked = solved.models[role], str(stored.get(role) or (settings.get("review_model") if role == "final_check" else "") or "")
        own = role in solved.explicit
        up = None if own else "opencode" if role in ("plan", "build") else "opencode:plan" if "plan" in solved.explicit else "opencode:build"
        line = look.line(f"opencode:{role}", roles.ROLE_LABELS[role], "opencode", dev, model=model, caller="opencode", switch=False)
        line.update(mode="fixed" if own else "inherit", inherit_from=up)
        if not own:
            line.update(chosen=None, warn=None)
        if asked and not own:          # 選んだモデルを使えないので、OpenCode が未指定と同じに扱っている
            line.update(chosen={"model": look.name(asked), "place": look.aim(asked, "opencode", "opencode").place}, warn=look.aim(asked, "opencode", "opencode").warn())
        lines.append(line)
    child = child_models.plan(settings, session)
    helper = look.line("opencode:child", "子エージェント", "subagent", dev, model=child["model"] or session, caller="opencode")
    if child["mode"] == "parent" or not child["model"]:
        helper.update(mode="inherit" if child["mode"] == "parent" else AUTO, inherit_from="opencode:build" if child["mode"] == "parent" else None, chosen=None,
                      warn=helper["warn"] if helper["enabled"] is False else None)
    if child["mode"] == "model" and child["fallback"]:
        helper.update(mode="fixed", chosen={"model": look.name(settings.get("child_model")), "place": look.aim(settings.get("child_model"), "subagent", "opencode").place},
                      warn=None if look.only_playing(settings.get("child_model")) else {"kind": "other", "text": child["reason"]})
    if child["mode"] == AUTO:
        helper["mode"] = AUTO
    if child["reason"] and helper["now"]:
        helper["now"]["reason"] = child["reason"]
    whole = look.line("opencode", "OpenCode", "opencode", edit("cloud") if picked else dev, model=session, caller="opencode", rows=[*lines, helper])
    if picked and not choice.ref:
        whole.update(chosen={"model": look.name(picked), "place": look.aim(picked, "opencode", "opencode").place}, warn=look.aim(picked, "opencode", "opencode").warn())
    return whole


def _cli(look: _Look, cli: str) -> dict[str, Any]:
    """契約で使う CLI。モデルは、CLI の側で選ぶ。"""
    from app.commander import accounts

    names = _accounts(cli)
    ready = [one for one in names if accounts.can_open(cli, one)]
    said = f"{CLI_NAMES[cli]} にログインしていません"
    return _row(f"cli:{cli}", CLI_NAMES[cli], edit("team"), now={"model": None, "place": cli, "reason": "モデルは、始めるときに選びます" if ready else said},
                details=[("アカウント", "・".join(_account_name(cli, one) for one in ready))], outside="always", limit="契約の枠", warn=None if ready else {"kind": "login", "text": said})


# ---------------------------------------------------------------- AI チーム


def _hands(look: _Look, ends: list[dict[str, Any]]) -> list[tuple[dict[str, Any], Aim]]:
    """担い手（CLI・アカウント・モデル）ごとの、動く物。"""
    from app.commander import accounts

    out = []
    for end in ends:
        cli, account, model = str(end.get("cli") or ""), str(end.get("account") or accounts.DEFAULT_ACCOUNT), str(end.get("model") or "")
        if cli == "opencode":
            held = next((one for one in accounts.opencode_connections() if one["name"] == account), None)
            aim = look.aim(model or (held or {}).get("model"), "nexarch", "opencode")
            if not look.has_cli("opencode"):
                aim = Aim(None, aim.place, "OpenCode が入っていません", False, "other", "OpenCode が入っていません")
        elif accounts.can_open(cli, account):
            aim = Aim(model or None, cli, "" if model else "CLI の既定のモデルです", details=(("アカウント", _account_name(cli, account)),))
        else:
            installed = look.has_cli(cli)
            said = f"{CLI_NAMES.get(cli, cli)} {'にログインしていません' if installed else 'が入っていません'}"
            aim = Aim(None, cli, said, False, "login" if installed else "other", said)
        out.append((end, aim))
    return out


def _hand_row(look: _Look, ident: str, label: str, to: dict[str, Any], ends: list[dict[str, Any]], *, fixed: bool, count: int = 1, note: str = "", spare: Iterable[dict[str, Any]] = ()) -> dict[str, Any]:
    """使える最初の担い手で動く（回復待ちはチームごとの事なので、新しいチームには無い）。spare は、特別な能力が要る仕事でだけ呼ぶ担い手。"""
    hands, called = _hands(look, ends), _hands(look, list(spare))
    only = ("その能力が要るときだけ", "・".join(dict.fromkeys(CLI_NAMES.get(str(end.get("cli")), "OpenCode") for end, _ in called)))
    if not hands:
        return _row(ident, label, to, warn={"kind": "other", "text": "担い手が決まっていません"}, now={"model": None, "place": None, "reason": "担い手が決まっていません"}, details=[only])
    at = next((index for index, (_, aim) in enumerate(hands) if aim.usable), None)
    end, aim = hands[at if at is not None else 0]
    first, top = hands[0]
    now = aim.now() or {"model": None, "place": aim.place, "reason": ""}
    if at:
        now["reason"] = "最初の担い手が使えないので、次の担い手です"
    local = aim.place in look.machines
    return _row(ident, label, to, mode="fixed" if fixed else AUTO, chosen={"model": look.name(first.get("model")) if first.get("cli") == "opencode" else first.get("model") or None, "place": top.place} if fixed else None,
                now=now, fallback=[{"model": one.model or look.name(held.get("model")), "place": one.place, "usable": one.usable} for held, one in hands[(at or 0) + 1:] if one.place],
                details=[*aim.details, ("考えるレベル", THINK.get(str(end.get("effort") or ""), str(end.get("effort") or ""))), ("同時", f"{count} 人" if count > 1 else ""), only],
                outside="never" if all(one.place in look.machines for _, one in [*hands, *called]) else "allowed" if local else "always",
                limit=look.limit(aim.place) or ("契約の枠" if aim.place in CLI_NAMES else None), warn={"kind": "other", "text": note} if note else top.warn())


def _team(look: _Look) -> list[dict[str, Any]]:
    from app.commander import settings, team_roles
    from app.models_mgmt import llm_tasks
    from app.placement import pick

    to = edit("team")

    def lead() -> dict[str, Any]:
        leader, note = team_roles.leader_resolution({"leader": team_roles.new_team_leader()})
        return _hand_row(look, "nexarch:leader", "リーダー", to, [leader], fixed=bool(settings.default_leader()), note=note)

    def member(index: int, role: dict[str, Any], name: str) -> dict[str, Any]:
        usable = team_roles.usable_chain(role)          # 仕事を始めるときと同じ列
        return _hand_row(look, f"nexarch:role:{index}", name, to, usable, fixed=chosen, count=int(role.get("count") or 1), spare=[one for one in team_roles.chain(role) if one not in usable])

    rows = [_safe("nexarch:leader", "リーダー", to, lead)]
    chosen = bool(_try(settings.default_roles, "AI チームの役", None, look.unread))
    for index, role in enumerate(_try(team_roles.new_team_roles, "AI チームの役", [], look.unread)):
        name = TIERS.get(str(role.get("name")), str(role.get("name") or "担い手"))
        rows.append(_safe(f"nexarch:role:{index}", name, to, lambda index=index, role=role, name=name: member(index, role, name)))

    def spot(kind: str, label: str) -> dict[str, Any]:
        how = pick.setting_of(kind)
        names = [one for one in how.machines if one in look.machines]
        fixed = how.mode == "fixed"
        top = look.machines.get(names[0]) if names else None
        rouse = wake.judge(wake.facts(nodes.get(top["id"]) or {"id": top["id"]}), wake.PERSON, prefs.wake(), named=fixed, allowed=how.wake,
                           need=wake.CHOSEN) if top and top["state"] == "asleep" else None
        ready = top is not None and (top["state"] == "ready" or rouse is not None and (rouse.ok or rouse.code == "ask"))
        said = f"{top['name']}：{top['note'] or '使えません'}" if top and not ready else "選んだ機械の登録がありません" if fixed and not top else ""
        reason = said or (top["note"] if top and top["state"] == "asleep" else "") if fixed else "頼むたびに、空いている機械を選びます"
        calm = top is not None and (top["id"] in look.playing or top["id"] in look.unsure)          # ゲーム中・まだ確かめていないは、困りごとに数えない
        return _row(f"nexarch:{kind}", label, edit("placement", "[data-testid='placement-kinds']"), mode="fixed" if fixed else AUTO, chosen={"model": None, "place": top["id"]} if top else None,
                    now={"model": None, "place": top["id"] if top else None, "reason": reason, "ok": look.runs(top["id"]) if top and said else not said},
                    fallback=[{"model": None, "place": one, "usable": look.runs(one)} for one in names[1:]],
                    warn={"kind": look.trouble(top["id"] if top else ""), "text": said} if said and not calm else None)

    places = [_safe(f"nexarch:{kind}", label, edit("placement", "[data-testid='placement-kinds']"), lambda kind=kind, label=label: spot(kind, label))
              for kind, label in (("team", "チームを動かす機械"), ("check", "確認のコマンドを動かす機械"))]
    whole = _safe("nexarch", "ローカルのモデルが担う役", edit("placement"), lambda: look.line("nexarch", "ローカルのモデルが担う役", "nexarch"))
    return [whole, *rows, *places] if llm_tasks.off_reason("nexarch") else [*rows, whole, *places]


# ---------------------------------------------------------------- 調査と資料


def _research(look: _Look) -> list[dict[str, Any]]:
    from app.knowledge import translate_queue
    from app.knowledge.reader import tiers

    def words() -> dict[str, Any]:
        model = translate_queue._load()["settings"].get("default_model") or ""  # noqa: SLF001 - 翻訳の既定のモデルは、ここにだけある
        task = next((one for one in look.usage("research")["tasks"]), None)
        line = look.line("translate", "資料の翻訳", "research", edit("library", "[data-testid='library-translate']"), model=model, inherit="research", switch=False)
        if task:
            line.update(enabled=task["enabled"] and not look.tasks["paused"])
            if not line["enabled"]:
                line["warn"] = {"kind": "off", "text": "翻訳の待ち行列は切になっています"}
        return line

    label = "調査・要約・特許など（資料を読む AI）"
    return [_safe("research", label, edit("placement"), lambda: look.line("research", label, "research")),
            _safe("reading", "資料の読み取り（OCR・表・図）", edit("library"), lambda: _reading(look, tiers.resolve(None))),
            _safe("translate", "資料の翻訳", edit("library"), words), *_search(look)]


def _reading(look: _Look, tier: Any) -> dict[str, Any]:
    """ページと図は、画像を読むモデル（vision.analyze）で読む。表専用の画像モデル（vision.table）があれば、表だけはそちらが先（knowledge/pdf_ingest.vlm_ask）。"""
    from app.knowledge.reader import tiers
    from app.models_mgmt import ai_gateway

    def target(capability: Any) -> str | None:
        try:
            return look.name(ai_gateway.glance(capability).model)
        except ai_gateway.AITargetUnavailable:
            return None

    now, warn, details = None, None, [("品質", tier.label)]
    if tier.vlm_scope == "none":
        now = {"model": None, "place": LOCAL_ID, "reason": "この品質では、画像のモデルを使いません"}
    else:
        model, table = target("vision.analyze"), target("vision.table") if tiers.table_vlm_enabled() else None
        details.append(("表の読み取り", table or ""))
        said = "画像を読めるモデルが、この機械にありません（文字の層だけで読みます）"
        if model or table:
            now = {"model": model or table, "place": LOCAL_ID, "reason": "" if model else "表だけを読みます。ページと図は、文字の層だけで読みます"}
        else:
            now, warn = {"model": None, "place": LOCAL_ID, "reason": said}, {"kind": "no_model", "text": said}
    return _row("reading", "資料の読み取り（OCR・表・図）", edit("library", "[data-testid='usage-library']"), now=now, details=details, warn=warn)


def _search(look: _Look) -> list[dict[str, Any]]:
    from app.models_mgmt import llama
    from app.workflows import cpu_reranker

    def serving(role: str) -> tuple[str, str] | None:
        """この機械に無いとき、手元のほかの機械が持っている物。"""
        found = nodes.first_serving_role(role, hand_only=True)
        return (look.name(found[0]) or found[0], look.place_of(found[1])) if found else None

    def found(role: str, said: str, without: str = "") -> tuple[dict[str, Any], dict[str, str] | None]:
        mine = llama.find_role_instance(role)
        there = (look.name(mine["alias"]) or str(mine["alias"]), LOCAL_ID) if mine else serving(role)
        away = look.machines.get(there[1]) if there else None
        if away and away["state"] != "ready":
            # その機械へ頼んで、つながらなければ控えは無い（rag._rerank_remote は None を返し、呼んだ側は検索の順のまま続ける）。
            # 寝ている・ゲーム中は普段のことなので、困りごとには数えず、理由だけ書く
            return {"model": there[0], "place": there[1], "reason": f"{away['name']}が使えない間は、{without}" if without else f"{away['name']}が使えません",
                    "ok": look.runs(away["id"])}, None
        return ({"model": there[0], "place": there[1], "reason": ""}, None) if there else ({"model": None, "place": LOCAL_ID, "reason": said}, {"kind": "no_model", "text": said})

    to = edit("models")

    def embed() -> dict[str, Any]:
        now, warn = found("embedding", "埋め込みのモデルがありません")
        return _row("embedding", "埋め込み（資料の検索）", to, now=now, warn=warn)

    def rank(key: str, label: str, fast: bool) -> dict[str, Any]:
        model = cpu_reranker.choose(fast)
        now, warn = {"model": None, "place": LOCAL_ID, "reason": "並べ替えをしません"}, None
        if model == "gpu":
            now, warn = found("reranker", "並べ替えのモデルがありません（検索の順のまま出します）", "検索の順のまま出します")
        elif model != "none":
            now = {"model": str(cpu_reranker.MODELS[model].get("name") or model), "place": LOCAL_ID, "reason": ""}
        own = cpu_reranker.selection()[key] != AUTO
        return _row(f"rerank:{key}", label, to, expert=True, enabled=model != "none", mode="fixed" if own else AUTO, chosen={"model": now["model"], "place": LOCAL_ID} if own and now["model"] else None, now=now, warn=warn)

    return [_safe("embedding", "埋め込み（資料の検索）", to, embed), *(_safe(f"rerank:{key}", label, to, lambda key=key, label=label, fast=fast: rank(key, label, fast))
            for key, label, fast in (("chat", "並べ替え（会話）", True), ("knowledge", "並べ替え（資料）", False)))]


# ---------------------------------------------------------------- ニュース


def _news(look: _Look) -> list[dict[str, Any]]:
    from app.news import cpu_llm, hub_jobs, imagegen
    from app.news import settings as news

    held, face = news.load(), edit("aitasks", "[data-testid='ai-usage-news']")

    def work(ident: str, label: str, model: str) -> dict[str, Any]:
        """ニュースの自動の作業 1 つ。従うのは、ニュースの割り当て。"""
        if model != cpu_llm.MODEL_ID:
            return look.line(ident, label, "news", face, model=model, caller="news", switch=False, inherit="news")
        (ready, why), name = cpu_llm.check_ready(), "ニュース用の小さいモデル（CPU）"
        return _row(ident, label, face, mode="fixed", chosen={"model": name, "place": LOCAL_ID}, now={"model": name if ready else None, "place": LOCAL_ID, "reason": why},
                    warn=None if ready else {"kind": "no_model", "text": why})

    def hub(ident: str, label: str) -> dict[str, Any]:
        """Noesis の仕事: 要約はまとめ用、取り出しは一言要約用のモデルで動く（hub_jobs.model_of）。種類で行き先が違えば、外へ出る方を前に出す。"""
        kinds = held["hub"]["jobs"]["kinds"]
        rows = [(said, work(ident, label, hub_jobs.model_of(kind, held))) for kind, said in (("summarize_hq", "質の高い要約"), ("extract_retry", "取り出し")) if kind in kinds]
        spots = [(said, f"{(row['now'] or {}).get('model') or '動かせない'}（{look.place_name((row['now'] or {}).get('place'))}）") for said, row in rows]
        draws = [("画像", "この機械の CPU")] if "image" in kinds else []
        if not rows:
            return _row(ident, label, face, now={"model": None, "place": LOCAL_ID, "reason": "この機械の CPU で描きます"} if draws else None)
        first = next((row for _, row in rows if row["outside"] == "always"), rows[0][1])
        return {**first, "details": [{"label": said, "value": value} for said, value in [*spots, *draws]], "warn": first["warn"] or next((row["warn"] for _, row in rows if row["warn"]), None)}

    def task_row(task: dict[str, Any]) -> dict[str, Any]:
        line, on = hub(task["id"], task["label"]) if task["id"] == "noesis_jobs" else work(task["id"], task["label"], str(task["model"] or "")), bool(task["enabled"]) and not look.tasks["paused"]
        line["enabled"] = on
        if not on:
            line["warn"] = {"kind": "off", "text": "自動の作業をまとめて止めています"} if task["enabled"] else None          # 1 つだけ切ったのは、利用者が選んだ事。困りごとに数えない
        return line

    def pictures() -> dict[str, Any]:
        draw = held["imagegen"]
        said = "" if imagegen.available(imagegen.normalize_tier(draw["tier"])) else "画像を描くモデルが入っていません"
        return _row("news_images", "記事のイメージ画像", edit("news"), expert=True, enabled=draw["enabled"], mode="fixed", chosen={"model": None, "place": LOCAL_ID},
                    now={"model": None, "place": LOCAL_ID, "reason": said or "この機械の CPU で描きます", "ok": not said}, warn={"kind": "no_model", "text": said} if said and draw["enabled"] else None)

    lines = [_safe(task["id"], task["label"], face, lambda task=task: task_row(task)) for task in look.usage("news")["tasks"]]
    lines.append(_safe("news_images", "記事のイメージ画像", edit("news"), pictures))
    return [_safe("news", "ニュース", edit("placement"), lambda: look.line("news", "ニュース", "news", caller="news", rows=lines)),
            _safe("noesis", "Noesis", edit("placement"), lambda: look.line("noesis", "Noesis", "noesis", expert=False))]


# ---------------------------------------------------------------- 作る（Add-on）


def _make(look: _Look) -> list[dict[str, Any]]:
    """Add-on ごとの、AI の割り当てと動かす機械。名前は登録から読む。"""
    from app.addons import registry

    def one(addon: dict[str, Any]) -> dict[str, Any] | None:
        talks, machine = "ai.inference" in (addon.get("granted_capabilities") or addon.get("host_capabilities") or []), str(addon.get("machine") or LOCAL_ID)
        on, said = bool(addon.get("enabled")), look.machines.get(machine, {})
        if not (talks or "gpu" in " ".join(addon.get("host_capabilities") or [])):
            return None                   # AI も GPU も使わない拡張機能
        ident, name = f"addon:{addon['id']}", str(addon.get("name") or addon["id"])[:60]
        where = ("動かす機械", look.machine(machine))
        if talks:
            line = look.line(ident, name, ident, edit("placement", "[data-testid='placement-kinds']"), expert=False)
            line["details"] = [{"label": where[0], "value": where[1]}, *line["details"]]
        else:
            line = _row(ident, name, edit("placement", "[data-testid='placement-kinds']"), mode="fixed" if machine != LOCAL_ID else AUTO, chosen={"model": None, "place": machine} if machine != LOCAL_ID else None,
                        now={"model": None, "place": machine, "reason": "モデルは、この拡張機能の中で選びます"}, details=[where])
        line["enabled"] = on and line["enabled"] is not False
        if on and not line["warn"] and said.get("state") not in ("ready", None) and not said.get("can_wake"):
            text = f"{said['name']}：{said['note'] or '使えません'}"
            if line["now"]:
                line["now"]["ok"] = look.runs(machine)
            if machine not in look.playing and machine not in look.unsure:
                line["warn"] = {"kind": look.trouble(machine), "text": text}
            elif line["now"]:
                line["now"]["reason"] = f"{text}。終わると使えます" if machine in look.playing else text
        if not on:
            line["warn"] = None
        return line

    rows, face = [], edit("placement", "[data-testid='placement-kinds']")
    for addon in registry.list_addons():
        ident, unread = str(addon.get("id") or "") if isinstance(addon, dict) else "", []
        line = _try(lambda addon=addon: one(addon), f"拡張機能 {ident}", None, unread)
        if line or unread and ident:
            rows.append(line or _broken(f"addon:{ident}", str(addon.get("name") or ident)[:60], face))
    return [*rows, _safe("addons", "拡張機能の既定", face, lambda: look.line("addons", "拡張機能の既定", "addon", expert=True))] if rows else []


# ---------------------------------------------------------------- そのほか


def _rest(look: _Look) -> list[dict[str, Any]]:
    from app.models_mgmt import auto_spread

    def gate() -> dict[str, Any]:
        line = look.line("gateway", "外のアプリからのゲートウェイ", "other", caller="api", expert=True)
        line["details"].append({"label": "混んだとき", "value": "空いている手元の機械へ分ける" if auto_spread.enabled() else "順番を待つ"})
        return line

    def flow(ident: str, label: str, **more: Any) -> dict[str, Any]:
        return _safe(ident, label, edit("placement"), lambda: look.line(ident, label, "workflow", caller="workflows", expert=True, **more))

    def rented() -> dict[str, Any]:
        stop = look.runpod_stop
        return _row("runpod", "RunPod（外部の GPU）", edit("runpod", "[data-testid='runpod-summary']"), enabled=not stop, now={"model": None, "place": "runpod", "reason": stop or "頼んだ時だけ借ります"},
                    details=[("お任せ", "入" if look.runpod["auto_enabled"] else "切"), ("自動停止", f"{look.runpod['idle_stop_min']} 分")], outside="always", limit=look.limit("runpod"),
                    warn={"kind": "other", "text": stop} if stop else None)

    # 予定・出来事で始まるワークフローは、人が待っていない仕事（node_router.unattended）: 眠っている機械を起こさず、代わりにも答えない
    return [flow("workflow", "ワークフロー"), flow("workflow:unattended", "予定・出来事で始まるワークフロー", background=True, inherit="workflow"),
            _safe("gateway", "外のアプリからのゲートウェイ", edit("placement"), gate), *([_safe("runpod", "RunPod（外部の GPU）", edit("runpod"), rented)] if look.runpod["key_set"] else [])]


GROUPS = (("talk", "会話と開発", _talk), ("team", "AI チーム（Nexarch）", _team), ("research", "調査と資料", _research), ("news", "ニュース", _news), ("make", "作る", _make), ("rest", "そのほか", _rest))


def collect() -> dict[str, Any]:
    look, groups = _Look(), []
    for ident, label, build in GROUPS:
        unread: list[str] = []
        rows = _try(lambda build=build: build(look), ident, [], unread)
        if rows or unread:
            groups.append({"id": ident, "label": label, "rows": rows, **({"error": UNREAD} if unread else {})})
    return {"places": look.places(groups), "groups": groups, "warnings": sum(1 for row in flat(groups) if row["warn"]), **({"errors": look.unread} if look.unread else {})}
