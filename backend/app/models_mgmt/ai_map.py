"""AI の早見表: どの作業が、どの機械・どのモデルで動くか（GET /api/v1/models/ai-map。docs/design-ai-map.md 5）。

今ある設定を読んで並べるだけ。「いま頼むと動く物」は、本番の選び方（ゲートウェイの振り分け node_router.destination・OpenCode の役・Nexarch の担い手）に
聞き、ここでは決めない。モデルを起動せず、寝ている機械を起こさず、外へも聞きに行かない。鍵・メール・宛先は入れない（アカウントは画面で付けた呼び名だけ）。
ファイルと DB を読むので、イベントループの外で呼ぶ。
"""
from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from app.models_mgmt import nodes
from app.models_mgmt.nodes import LOCAL_ID

logger = logging.getLogger("control_deck.models_mgmt.ai_map")

AUTO = "auto"
# 用途（usage_placement）→ それを見せる行。「従う」の先を引くのに使う
ROWS = {"assistant": "assistant", "opencode": "opencode", "subagent": "opencode:child", "nexarch": "nexarch", "noesis": "noesis", "news": "news", "research": "research",
        "addon": "addons", "workflow": "workflow", "other": "gateway"}
# 変える面（frontend/src/features/settings/registry.ts の面の id → 場所の名前。tests/test_ai_map.py が食い違いを落とす）
FACES = {"aitasks": "AI の使い方 › 入り切り", "usage": "AI の使い方 › チャットと記憶", "research": "AI の使い方 › 調査", "library": "AI の使い方 › 資料", "dev": "AI の使い方 › 開発",
         "team": "AI の使い方 › AI チーム", "models": "AI を動かす場所 › この機械", "placement": "AI を動かす場所 › 仕事の配り方", "runpod": "AI を動かす場所 › 外部の GPU",
         "cloud": "AI を動かす場所 › クラウドの AI", "news": "ニュースと Noesis", "extensions": "機能と拡張 › 拡張機能"}
CLI_NAMES = {"claude": "Claude Code", "codex": "Codex", "gemini": "Gemini CLI"}
THINK = {"off": "考えない", "low": "低", "medium": "中", "high": "高", "xhigh": "最高", "minimal": "最小", "max": "最大"}
TIERS = {"explore": "調べる", "implement": "実装", "review": "評価", "hard": "難所", "prove": "証明"}          # 組み込みの役の呼び名（LeaderTimeline.tsx の TIER_LABEL と同じ）
ENGINES = {"haas": "Haas（日本語）", "haas-v15": "Haas v1.5（日本語）", "parakeet-en": "Parakeet（英語）", "auto-ja-en": "日英を自動で聞き分け", "whisper": "Whisper",
           "supertonic-3": "Supertonic 3", "irodori-mf": "Irodori（GPU）", "irodori-cpu": "Irodori（CPU）"}


@dataclass
class Aim:
    """1 つの頼みの行き先。kind は困っている種類（空なら困っていない）、said はその 1 文。"""
    model: str | None = None
    place: str | None = None
    reason: str = ""
    usable: bool | None = True
    kind: str = ""
    said: str = ""
    details: tuple[tuple[str, str], ...] = ()

    def now(self) -> dict[str, Any] | None:
        return {"model": self.model, "place": self.place, "reason": self.reason} if self.model or self.place or self.reason else None

    def warn(self) -> dict[str, str] | None:
        return {"kind": self.kind, "text": self.said} if self.kind else None


def edit(face: str, anchor: str | None = None, query: str = "") -> dict[str, Any]:
    return {"to": f"/settings/{face}{query}", "anchor": anchor, "where": FACES[face]}


def _row(ident: str, label: str, to: dict[str, Any], *, expert: bool = False, enabled: bool | None = None, mode: str = AUTO, inherit: str | None = None, chosen: dict | None = None,
         now: dict | None = None, fallback: Iterable[dict] = (), details: Iterable[tuple[str, str]] = (), outside: str = "never", limit: str | None = None, warn: dict | None = None,
         rows: list[dict] | None = None) -> dict[str, Any]:
    out = {"id": ident, "label": label, "expert": expert, "enabled": enabled, "mode": None if rows else "inherit" if inherit else mode, "inherit_from": None if rows else inherit,
           "chosen": chosen, "now": now, "fallback": list(fallback), "details": [{"label": name, "value": value} for name, value in details if value], "outside": outside,
           "limit": limit, "edit": to, "warn": warn}
    return {**out, "rows": rows} if rows else out


def _size(tokens: int | None) -> str:
    return f"{round(tokens / 1000)}K" if tokens else ""


class _Look:
    """1 回分の控え（同じ設定を何度も読まない）。"""

    def __init__(self) -> None:
        from app.home import machines
        from app.integrations.opencode import zen
        from app.models_mgmt import cloud, gateway, llm_tasks, local_llm, runpod
        from app.workflows.router import _auto_target, _model_labels

        self.labels = _model_labels()
        self.auto = _auto_target(self.labels)
        self.local = {str(item["alias"]): item for item in local_llm.list_instances() if item.get("alias")}
        self.nodes = {node["id"]: node for node in nodes.list_nodes()}
        self.base = gateway.base_url()
        self.tasks = llm_tasks.view()
        self.clouds = {one["id"]: one for one in cloud.status()["providers"]}
        self.runpod, self.runpod_stop, self.zen = runpod.settings(), runpod.block_reason(), zen.configured()
        parts = machines.roles()
        self.machines = {LOCAL_ID: {"id": LOCAL_ID, "name": machines.name_here(), "type": "machine", "role": parts[LOCAL_ID], "state": "ready", "note": "", "can_wake": False}}
        self.playing: set[str] = set()            # ゲーム・配信で空けている機械。終われば戻るので、困りごとに数えない
        for node in machines.others():
            said = machines.brief(node)
            if said["state"] == "gaming":
                self.playing.add(node["id"])
            self.machines[node["id"]] = {"id": node["id"], "name": node["name"], "type": "machine", "role": parts.get(node["id"], "node"), "can_wake": said["can_wake"], "note": said["reason"],
                                         "state": {"ready": "ready", "working": "ready", "asleep": "asleep", "waking": "asleep", "off": "off"}.get(said["state"], "unreachable")}
        self.clis: dict[str, bool] = {}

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

    def aim(self, model: str | None, usage: str, caller: str = "") -> Aim:
        """このモデル（空・auto は自動）を、この用途で頼むと、どこの何で動くか。"""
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
        return self._hand(name, usage)

    def _cloud(self, name: str, caller: str) -> Aim:
        from app.models_mgmt import cloud

        provider = name.removeprefix(cloud.PREFIX).partition("/")[0]
        try:
            target = cloud.resolve(name, caller=caller)
        except cloud.CloudError as exc:          # 送ってよいか・有効か・上限に達したかは、送るときと同じ関所が答える
            return Aim(None, provider, str(exc), False, "other" if self.clouds.get(provider, {}).get("configured") else "no_key", str(exc))
        return Aim(self.name(name), provider, details=(("文脈", _size(cloud.context_length(target.provider, target.model))),))

    def _hand(self, name: str, usage: str) -> Aim:
        from app.models_mgmt import node_router, usage_placement

        placed = usage_placement.resolve(usage)
        first = nodes.get(placed["chain"][0]["node"]) if placed["chain"] else None
        found = node_router.destination(name, usage)
        if found is not None:
            return self._there(*found, name, usage, first)
        aim = self._here(name)
        if first is None:
            if placed["chain"] and not aim.kind:
                aim.kind, aim.said = "unreachable", "選んだ機械の登録がありません"
            return aim
        who, state = self.machine(first["id"]), self.machines.get(first["id"], {})
        said = f"{who}：{state.get('note') or '使えません'}"
        trouble, held = self.trouble(first["id"]), placed["chain"][0]["model"]
        if first["id"] in self.playing and held and first.get("models") and held not in first["models"]:          # ゲームが終わっても使えない
            trouble, said = "no_model", f"{who} に、選んだモデルがありません"
        if state.get("state") == "ready":                 # 機械は起きているが、選んだモデルを持っていない・時間などの条件に合わない
            trouble, said = ("", "") if placed["chain"][0]["when"] else ("no_model", f"{who} に、選んだモデルがありません")
        if placed["last"] in ("wait", "refuse"):
            then, playing = "使えるようになるまで待ちます" if placed["last"] == "wait" else "使えない間は断ります", first["id"] in self.playing
            return Aim(None, first["id"], f"{said}。{then}" if playing else then, False, trouble or ("" if playing else "other"), said or f"{who} を使えません")
        aim.reason = f"{self.because(first['id'])}、この機械で動きます" if said else aim.reason
        if not aim.kind:
            aim.kind, aim.said = trouble, said
        return aim

    def _there(self, node: dict[str, Any], model: str, asked: str, usage: str, first: dict[str, Any] | None) -> Aim:
        from app.models_mgmt import node_router, node_wake

        place = self.place_of(node)
        aim = Aim(self.name(model), place, details=self._far(node, model))
        if first is not None and first["id"] != node["id"]:
            who, state = self.machine(first["id"]), self.machines.get(first["id"], {})
            if state.get("state") != "ready":
                aim.reason, aim.kind = f"{self.because(first['id'])}、次の候補です", self.trouble(first["id"])
                aim.said = f"{who}：{state.get('note') or '使えません'}"
        if nodes.is_available(node):
            return aim
        who, state = self.machine(node["id"]), self.machines.get(node["id"], {})
        if nodes.is_wakeable(node) and node_wake.wakes_on_use(node):          # 起こして使うのが決まりの動き。困ってはいない
            aim.reason = f"{who} は眠っています。頼むと起こして使います"
            return aim
        kind, said = self.trouble(node["id"]), f"{who}：{state.get('note') or '使えません'}"
        stand = node_router.standing(asked, usage)
        if stand is not None:
            here = self._here(str(stand.get("alias") or AUTO))
            return Aim(here.model, LOCAL_ID, f"{self.because(node['id'])}、この機械が代わりに答えます", True, kind, said, here.details)
        return Aim(None, place, f"{self.because(node['id'])}、答えられません", False, kind, said)

    def _here(self, name: str) -> Aim:
        """この機械で動くとき。"""
        from app.models_mgmt import compaction, parallel_slots, thinking, weights

        alias = (self.auto or {}).get("alias") or "" if name == AUTO else name
        item = self.local.get(alias)
        if item is None and name == AUTO and self.auto:              # この機械に使えるモデルが無く、手元のほかの機械のモデルになる
            serving = next((node for node in nodes.nodes_serving(alias)), None)
            return Aim(self.name(alias), self.place_of(serving) if serving else None, "この機械に使えるモデルが無いので、ほかの機械で動きます")
        if item is None or not weights.usable(item):
            said = "使えるモデルがありません" if name == AUTO else f"{self.name(name)} がありません"
            return Aim(None, LOCAL_ID, said, False, "no_model", said)
        spec = thinking.spec(item.get("think"), item.get("think_budget_tokens"))
        return Aim(self.name(alias), LOCAL_ID, "" if item.get("loaded") else "頼むと読み込みます", details=(
            ("考えるレベル", "" if spec.mode == AUTO else f"{spec.budget_tokens:,} トークンまで" if spec.mode == "custom" else THINK.get(spec.mode, spec.mode)),
            ("文脈", _size(compaction.window_of(item))), ("並列", str(parallel_slots.slots_of(item)))))

    def _far(self, node: dict[str, Any], model: str) -> tuple[tuple[str, str], ...]:
        return (("文脈", _size(int(nodes.fact_of(node, model).get("ctx") or 0))), ("並列", str(nodes.slots_total(node))))

    # ---- 用途 1 つの行

    def usage(self, ident: str) -> dict[str, Any]:
        return next((one for one in self.tasks["usages"] if one["id"] == ident), {"enabled": True, "expert": False, "tasks": []})

    def line(self, ident: str, label: str, usage: str, to: dict[str, Any] | None = None, *, model: str = "", caller: str = "", switch: bool = True, inherit: str | None = None, **more: Any) -> dict[str, Any]:
        """用途の割り当て（usage_placement）と、指定したモデルから 1 行を作る。inherit はモデルの従う先（無ければ、割り当ての親から決める）。"""
        from app.models_mgmt import llm_tasks, usage_placement
        from app.security import caller_tier

        placed, line = usage_placement.resolve(usage), usage_placement.lineage(usage)
        named = "" if str(model or AUTO) == AUTO else model
        aim, own = self.aim(model, usage, caller), not inherit and placed["from"] == usage and placed["mode"] != AUTO
        above = placed["from"] if placed["from"] and placed["from"] != usage else next((one for one in line[1:] if one != "other"), "")
        follows = None if named or own else inherit or ROWS.get(above)
        follows = None if follows == ident else follows
        chain = [] if named and caller_tier.outside_model(named.removeprefix("controldeck/")) else placed["chain"]
        where = (self.spot(chain[0]["node"]) if chain else LOCAL_ID if placed["last"] == "local" else None) if own else None
        chosen = {"model": self.name(named or (chain[0]["model"] if own and chain else "")), "place": where or (aim.place if named else None)} if named or own else None
        off = llm_tasks.off_reason(usage) if switch else ""
        warn = {"kind": "off", "text": off.partition("（")[0]} if off else None if follows else aim.warn()          # 従っている行の困りごとは、従う先の行に 1 回だけ出す
        outside = bool(caller_tier.outside_model(named.removeprefix("controldeck/"))) if named else False
        return _row(ident, label, to or edit("placement", f"[data-usage-row='{usage.partition(':')[0]}']"), **{
            "enabled": not off if switch else None, "mode": "fixed" if named or own else AUTO, "inherit": follows, "chosen": chosen, "now": aim.now(), "fallback": self._next(chain, placed["last"], aim) or self._helpers(named, usage, aim),
            "details": aim.details, "outside": "always" if outside else self.may_leave(caller), "limit": self.limit(aim.place), "warn": warn, **more})

    def _next(self, chain: list[dict[str, Any]], last: str, aim: Aim) -> list[dict[str, Any]]:
        """いま動く物がだめなときの、次の候補。"""
        from app.models_mgmt import node_wake

        out = []
        for item in chain:
            node = nodes.get(item["node"])
            if node is None:
                continue
            ready = nodes.is_available(node) or not item["when"] and nodes.is_wakeable(node) and node_wake.wakes_on_use(node)
            out.append({"model": self.name(item["model"]), "place": self.place_of(node), "usable": bool(ready)})
        here = next((at for at, one in enumerate(out) if one["place"] == aim.place), None)
        out = out[here + 1:] if here is not None else []
        if last in (AUTO, "local") and aim.place not in (None, LOCAL_ID) and aim.place in self.machines:
            out.append({"model": (self.auto or {}).get("name") or None, "place": LOCAL_ID, "usable": self.auto is not None and (self.auto.get("alias") in self.local)})
        return out

    def _helpers(self, named: str, usage: str, aim: Aim) -> list[dict[str, Any]]:
        """「自動」がこの機械で動くとき、埋まっていたら回る先（auto_spread）。"""
        from app.models_mgmt import auto_spread

        if named or aim.place != LOCAL_ID or not aim.usable:
            return []
        rows = [(node["id"], model, nodes.state(node["id"]).healthy is not None) for node, model in auto_spread.helpers(AUTO, usage)]          # まだ一度も確かめていない機械は、分からない
        return [{"model": self.name(model) if sure else None, "place": ident, "usable": model is not None if sure else None} for ident, model, sure in rows]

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
            installed = self.has_cli(cli)
            if installed or cli in seen:
                ready = any(accounts.can_open(cli, one) for one in _accounts(cli)) if installed else False
                out.append(_place(cli, name, "cli", "ready" if ready else "login" if installed else "off", "" if ready else "ログインが要ります" if installed else "入っていません"))
        if self.runpod["key_set"] or "runpod" in seen:
            state = "no_key" if not self.runpod["key_set"] else "off" if self.runpod_stop else "ready"
            out.append(_place("runpod", "RunPod", "gpu_cloud", state, self.runpod_stop))
        return out


def _place(ident: str, name: str, kind: str, state: str, note: str) -> dict[str, Any]:
    return {"id": ident, "name": name, "type": kind, "role": None, "state": state, "note": note, "can_wake": False}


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

    rows = [look.line("assistant", "AI アシスタントの会話", "assistant", caller="assistant"), _titles(look), _eyes(look), *_speech(look)]
    if look.has_cli("opencode"):
        rows.append(_opencode(look))
    return rows + [_cli(look, cli) for cli in ("claude", "codex", "gemini") if look.has_cli(cli)]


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


def _speech(look: _Look) -> list[dict[str, Any]]:
    from app.speech import settings as speech
    from app.workflows import asr

    held, ready = speech.load(), asr.engine_ready(asr.selected_engine())
    missing = {"kind": "no_model", "text": "聞き取りのモデルが入っていません"}
    ears, voice = ENGINES.get(str(held["asr"]), str(held["asr"])), ENGINES.get(str(held["tts"]), str(held["tts"]))
    return [_row("asr", "音声の聞き取り", edit("models"), mode="fixed", chosen={"model": ears, "place": LOCAL_ID}, now={"model": ears, "place": LOCAL_ID, "reason": ""} if ready else
                 {"model": None, "place": LOCAL_ID, "reason": missing["text"]}, warn=None if ready else missing),
            _row("tts", "読み上げ", edit("models"), mode="fixed", chosen={"model": voice, "place": LOCAL_ID}, now={"model": voice, "place": LOCAL_ID, "reason": ""})]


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


def _hand_row(look: _Look, ident: str, label: str, to: dict[str, Any], ends: list[dict[str, Any]], *, fixed: bool, count: int = 1, note: str = "") -> dict[str, Any]:
    """使える最初の担い手で動く（回復待ちはチームごとの事なので、新しいチームには無い）。"""
    hands = _hands(look, ends)
    if not hands:
        return _row(ident, label, to, warn={"kind": "other", "text": "担い手が決まっていません"}, now={"model": None, "place": None, "reason": "担い手が決まっていません"})
    at = next((index for index, (_, aim) in enumerate(hands) if aim.usable), None)
    end, aim = hands[at if at is not None else 0]
    first, top = hands[0]
    now = aim.now() or {"model": None, "place": aim.place, "reason": ""}
    if at:
        now["reason"] = "最初の担い手が使えないので、次の担い手です"
    local = aim.place in look.machines
    return _row(ident, label, to, mode="fixed" if fixed else AUTO, chosen={"model": look.name(first.get("model")) if first.get("cli") == "opencode" else first.get("model") or None, "place": top.place} if fixed else None,
                now=now, fallback=[{"model": one.model or look.name(held.get("model")), "place": one.place, "usable": one.usable} for held, one in hands[(at or 0) + 1:] if one.place],
                details=[*aim.details, ("考えるレベル", THINK.get(str(end.get("effort") or ""), str(end.get("effort") or ""))), ("同時", f"{count} 人" if count > 1 else "")],
                outside="never" if all(one.place in look.machines for _, one in hands) else "allowed" if local else "always",
                limit=look.limit(aim.place) or ("契約の枠" if aim.place in CLI_NAMES else None), warn={"kind": "other", "text": note} if note else top.warn())


def _team(look: _Look) -> list[dict[str, Any]]:
    from app.commander import settings, team_roles
    from app.models_mgmt import llm_tasks
    from app.placement import pick

    held, to = settings.default_leader(), edit("team")
    leader, note = team_roles.leader_resolution({"leader": team_roles.new_team_leader()})
    rows = [_hand_row(look, "nexarch:leader", "リーダー", to, [leader], fixed=bool(held), note=note)]
    chosen = bool(settings.default_roles())
    for index, role in enumerate(team_roles.new_team_roles()):
        rows.append(_hand_row(look, f"nexarch:role:{index}", TIERS.get(str(role.get("name")), str(role.get("name") or "担い手")), to, team_roles.chain(role), fixed=chosen, count=int(role.get("count") or 1)))
    for kind, label in (("team", "チームを動かす機械"), ("check", "確認のコマンドを動かす機械")):
        how = pick.setting_of(kind)
        names = [one for one in how.machines if one in look.machines]
        fixed = how.mode == "fixed"
        top = look.machines.get(names[0]) if names else None
        ready = top is not None and (top["state"] == "ready" or top["state"] == "asleep" and top["can_wake"] and how.wake)
        said = f"{top['name']}：{top['note'] or '使えません'}" if top and not ready else "選んだ機械の登録がありません" if fixed and not top else ""
        reason = said or ("眠っています。頼むと起こして使います" if top and top["state"] == "asleep" else "") if fixed else "頼むたびに、空いている機械を選びます"
        rows.append(_row(f"nexarch:{kind}", label, edit("placement", "[data-testid='placement-kinds']"), mode="fixed" if fixed else AUTO, chosen={"model": None, "place": top["id"]} if top else None,
                         now={"model": None, "place": top["id"] if top else None, "reason": reason}, fallback=[{"model": None, "place": one, "usable": look.machines[one]["state"] == "ready"} for one in names[1:]],
                         warn={"kind": look.trouble(top["id"] if top else ""), "text": said} if said and not (top and top["id"] in look.playing) else None))
    whole = look.line("nexarch", "ローカルのモデルが担う役", "nexarch")
    off = llm_tasks.off_reason("nexarch")
    return [*rows[:-2], whole, *rows[-2:]] if not off else [whole, *rows]


# ---------------------------------------------------------------- 調査と資料


def _research(look: _Look) -> list[dict[str, Any]]:
    from app.knowledge import translate_queue
    from app.knowledge.reader import tiers

    tier = tiers.resolve(None)
    words = translate_queue._load()["settings"].get("default_model") or ""  # noqa: SLF001 - 翻訳の既定のモデルは、ここにだけある
    task = next((one for one in look.usage("research")["tasks"]), None)
    rows = [look.line("research", "調査・要約・特許など（資料を読む AI）", "research"), _reading(look, tier)]
    translate = look.line("translate", "資料の翻訳", "research", edit("library", "[data-testid='library-translate']"), model=words, inherit="research", switch=False)
    if task:
        translate.update(enabled=task["enabled"] and not look.tasks["paused"])
        if not translate["enabled"]:
            translate["warn"] = {"kind": "off", "text": "翻訳の待ち行列は切になっています"}
    return [*rows, translate, *_search(look)]


def _reading(look: _Look, tier: Any) -> dict[str, Any]:
    """表・図は、表専用の画像モデル（あれば）か、この機械の画像を読めるモデルで読む。"""
    from app.models_mgmt import ai_gateway, gateway

    now, warn, details = None, None, [("品質", tier.label)]
    if tier.vlm_scope == "none":
        now = {"model": None, "place": LOCAL_ID, "reason": "この品質では、画像のモデルを使いません"}
    else:
        try:
            now = {"model": look.name(ai_gateway._table_target().model), "place": LOCAL_ID, "reason": "表専用のモデルです"}  # noqa: SLF001 - 選び方は 1 つ
        except ai_gateway.AITargetUnavailable:
            item = look.local.get((look.auto or {}).get("alias") or "")
            if item and gateway.instance_sees_images(item):
                now = {"model": look.name(item["alias"]), "place": LOCAL_ID, "reason": ""}
            else:
                said = "画像を読めるモデルが、この機械にありません（文字の層だけで読みます）"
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
            return {"model": there[0], "place": there[1], "reason": f"{away['name']}が使えない間は、{without}" if without else f"{away['name']}が使えません"}, None
        return ({"model": there[0], "place": there[1], "reason": ""}, None) if there else ({"model": None, "place": LOCAL_ID, "reason": said}, {"kind": "no_model", "text": said})

    to = edit("models")
    now, warn = found("embedding", "埋め込みのモデルがありません")
    rows = [_row("embedding", "埋め込み（資料の検索）", to, now=now, warn=warn)]
    picked = cpu_reranker.selection()
    for key, label, fast in (("chat", "並べ替え（会話）", True), ("knowledge", "並べ替え（資料）", False)):
        model = cpu_reranker.choose(fast)
        now, warn = {"model": None, "place": LOCAL_ID, "reason": "並べ替えをしません"}, None
        if model == "gpu":
            now, warn = found("reranker", "並べ替えのモデルがありません（検索の順のまま出します）", "検索の順のまま出します")
        elif model != "none":
            now = {"model": str(cpu_reranker.MODELS[model].get("name") or model), "place": LOCAL_ID, "reason": ""}
        own = picked[key] != AUTO
        rows.append(_row(f"rerank:{key}", label, to, expert=True, enabled=model != "none", mode="fixed" if own else AUTO, chosen={"model": now["model"], "place": LOCAL_ID} if own and now["model"] else None, now=now, warn=warn))
    return rows


# ---------------------------------------------------------------- ニュース


def _news(look: _Look) -> list[dict[str, Any]]:
    from app.news import cpu_llm
    from app.news import settings as news

    held, face, lines = news.load(), edit("aitasks", "[data-testid='ai-usage-news']"), []
    usage = look.usage("news")
    for task in usage["tasks"]:
        model, on = str(task["model"] or ""), bool(task["enabled"]) and not look.tasks["paused"]
        if model == cpu_llm.MODEL_ID:
            there = {"model": "ニュース用の小さいモデル（CPU）", "place": LOCAL_ID}
            line = _row(task["id"], task["label"], face, mode="fixed", chosen=dict(there), now={**there, "reason": ""})
        else:
            line = look.line(task["id"], task["label"], "news", face, model=model, caller="news", switch=False, inherit="news")
        line["enabled"] = on
        if not on:
            line["warn"] = {"kind": "off", "text": "自動の作業をまとめて止めています"} if task["enabled"] else None          # 1 つだけ切ったのは、利用者が選んだ事。困りごとに数えない
        lines.append(line)
    draw = held["imagegen"]
    lines.append(_row("news_images", "記事のイメージ画像", edit("news"), expert=True, enabled=draw["enabled"], mode="fixed", chosen={"model": None, "place": LOCAL_ID},
                      now={"model": None, "place": LOCAL_ID, "reason": "この機械の CPU で描きます"}))
    return [look.line("news", "ニュース", "news", caller="news", rows=lines), look.line("noesis", "Noesis", "noesis", expert=False)]


# ---------------------------------------------------------------- 作る（Add-on）


def _make(look: _Look) -> list[dict[str, Any]]:
    """Add-on ごとの、AI の割り当てと動かす機械。名前は登録から読む。"""
    from app.addons import registry

    rows = []
    for addon in registry.list_addons():
        talks, machine = "ai.inference" in (addon.get("granted_capabilities") or addon.get("host_capabilities") or []), str(addon.get("machine") or LOCAL_ID)
        on, said = bool(addon.get("enabled")), look.machines.get(machine, {})
        if not (talks or "gpu" in " ".join(addon.get("host_capabilities") or [])):
            continue                      # AI も GPU も使わない拡張機能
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
            if machine not in look.playing:
                line["warn"] = {"kind": look.trouble(machine), "text": text}
            elif line["now"]:
                line["now"]["reason"] = f"{text}。終わると使えます"
        if not on:
            line["warn"] = None
        rows.append(line)
    return [*rows, look.line("addons", "拡張機能の既定", "addon", expert=True)] if rows else []


# ---------------------------------------------------------------- そのほか


def _rest(look: _Look) -> list[dict[str, Any]]:
    from app.models_mgmt import auto_spread

    gate = look.line("gateway", "外のアプリからのゲートウェイ", "other", caller="api", expert=True)
    gate["details"].append({"label": "混んだとき", "value": "空いている手元の機械へ分ける" if auto_spread.enabled() else "順番を待つ"})
    rows = [look.line("workflow", "ワークフロー", "workflow", caller="workflows", expert=True), gate]
    if look.runpod["key_set"]:
        stop = look.runpod_stop
        rows.append(_row("runpod", "RunPod（外部の GPU）", edit("runpod", "[data-testid='runpod-summary']"), enabled=not stop, now={"model": None, "place": "runpod", "reason": stop or "頼んだ時だけ借ります"},
                         details=[("お任せ", "入" if look.runpod["auto_enabled"] else "切"), ("自動停止", f"{look.runpod['idle_stop_min']} 分")], outside="always", limit=look.limit("runpod"),
                         warn={"kind": "other", "text": stop} if stop else None))
    return rows


GROUPS = (("talk", "会話と開発", _talk), ("team", "AI チーム（Nexarch）", _team), ("research", "調査と資料", _research), ("news", "ニュース", _news), ("make", "作る", _make), ("rest", "そのほか", _rest))


def collect() -> dict[str, Any]:
    look, groups = _Look(), []
    for ident, label, build in GROUPS:
        try:
            rows = build(look)
        except Exception:  # noqa: BLE001 - 1 つのまとまりが読めなくても、ほかは見せる
            logger.warning("早見表のまとまりを読めません: %s", ident, exc_info=True)
            continue
        if rows:
            groups.append({"id": ident, "label": label, "rows": rows})
    return {"places": look.places(groups), "groups": groups, "warnings": sum(1 for row in flat(groups) if row["warn"])}
