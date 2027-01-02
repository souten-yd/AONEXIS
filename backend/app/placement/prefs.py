"""「まかせ方」の設定 2 つ（data/placement.json の prefs。約束は docs/design-one-computer.md の 3 節）。

- wake「休んでいる機械」= auto（自動で起こす）| ask（聞いてから）| never（起こさない）。選ぶまでは無い物とし、placement/wake.py は前の版のとおりに答える。
- outside「家の外の AI」= never（使わない）| ask（聞いてから）| auto（上限まで自動）。ここには写しを持たない: 使うか・どこまでかの正本は、
  RunPod の「お任せ」と 1 日の上限（models_mgmt/runpod.py）と、クラウドの「外部への送信」と月の上限（models_mgmt/cloud.py）のまま。
  ここに残すのは、先に聞くか（ask）と、「使わない」にする前に許していた所（before。戻すときに、それより広げないため）だけ。
  ほかの画面で「お任せ」や「外部への送信」を変えれば、その値がそのままここの答えに出る。
"""
from __future__ import annotations

import contextlib
import contextvars
import threading
from collections.abc import Iterator
from typing import Any

from app.models_mgmt import cloud, nodes, runpod
from app.placement import store
from app.power import policy

WAKE = ("auto", "ask", "never")
OUTSIDE = ("never", "ask", "auto")
RUNPOD_AT, CLOUD_AT = "/settings/runpod", "/settings/cloud"
NO_WAKE_HEADER = "X-Placement-Wake"     # 頼みの見出し。no なら、その頼みの間は、休んでいる機械を起こさず、聞きもせず、いま使える所で動かす
SKIP = "skip"                          # wanted() の答えの 1 つ: この頼みでは起こさない
_KEY = "prefs"
_lock = threading.Lock()
_skip: contextvars.ContextVar[bool] = contextvars.ContextVar("placement_skip_wake", default=False)


class PrefError(ValueError):
    def __init__(self, message: str, where: str = "") -> None:
        super().__init__(message)
        self.where = where                 # 直す所（設定の場所）


def _read() -> dict[str, Any]:
    return store.raw(_KEY)


def wake() -> str | None:
    """「休んでいる機械」。まだ選んでいなければ None。"""
    value = _read().get("wake")
    return value if value in WAKE else None


def wanted() -> str | None:
    """いまの頼みに効く「休んでいる機械」。「起こさずに」と頼まれていれば SKIP、ほかは wake() と同じ。"""
    return SKIP if _skip.get() else wake()


def skip(on: bool) -> None:
    """この task の仕事を、「起こさずに」動かすか（順番を待った Job は、頼みの文脈の外で始まる。jobs/service.py の _run_job）。"""
    _skip.set(on)


@contextlib.contextmanager
def skipping(on: bool) -> Iterator[None]:
    """この間に始める仕事だけを、「起こさずに」動かすか（会話の送信待ち・再起動の後の続き。自分の頼み方を覚えていて、付け直す）。"""
    token = _skip.set(on)
    try:
        yield
    finally:
        _skip.reset(token)


def skip_header() -> dict[str, str]:
    """この頼みから出す内部の依頼にも、「起こさずに」を伝える見出し。"""
    return {NO_WAKE_HEADER: "no"} if _skip.get() else {}


class ReadSkip:
    """頼みの見出し（NO_WAKE_HEADER）を、その頼みの間だけ覚える。頼みから始めた裏の仕事（会話の回・Job・チーム）も、同じ決まりで動く（Job は自分で覚える）。"""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        held = [value for name, value in scope.get("headers") or [] if name == NO_WAKE_HEADER.lower().encode()]
        with skipping(any(value.strip().lower() == b"no" for value in held)):
            await self.app(scope, receive, send)


def _shown_wake() -> str:
    """選ぶ前に画面へ出す値: 前の設定で、自動で起こす物が 1 つでもあれば auto。"""
    able = any((node.get("power") or {}).get("auto_wake") for node in nodes.list_nodes()) or any(store.get(kind).wake for kind in store.KINDS)
    return "auto" if able else "never"


class _Ways:
    """家の外の AI の出口 2 つの、いまの値。"""

    def __init__(self) -> None:
        pod, state = runpod.settings(), cloud.status()
        self.providers = [one for one in state["providers"] if one["enabled"] and one["configured"]]
        self.runpod_key = pod["key_set"]
        self.runpod = pod["key_set"] and pod["auto_enabled"]
        self.egress = [caller for caller, on in state["egress"].items() if on]
        self.cloud = bool(self.providers and self.egress)
        self.available = self.runpod_key or bool(self.providers)
        self.open = self.runpod or self.cloud
        rows = [(RUNPOD_AT, bool(pod["daily_limit_usd"]))] if self.runpod else []
        rows += [(CLOUD_AT, all(one["monthly_budget_usd"] > 0 for one in self.providers))] if self.cloud else []
        if not rows:                        # 閉じているとき: 鍵のある所の上限を見せる
            rows = [(RUNPOD_AT, bool(pod["daily_limit_usd"]))] if self.runpod_key else [(CLOUD_AT, bool(self.providers) and all(one["monthly_budget_usd"] > 0 for one in self.providers))]
        missing = next((where for where, limited in rows if not limited), "")
        self.limit = {"set": not missing, "where": missing or rows[0][0]}


def _outside(ways: _Ways, held: Any) -> str:
    if not ways.open:
        return "never"
    if isinstance(held, dict) and (held.get("ask") or not ways.limit["set"]):      # 自動を選んだ後で上限が消えたら、聞いてからに戻る
        return "ask"
    return "auto"


def outside() -> str:
    """「家の外の AI」。選んでいなければ、いまの「お任せ」と「外部への送信」を読み替えた値。"""
    return _outside(_Ways(), _read().get("outside"))


def outside_gate() -> str:
    """家の外へ送る前の決まり: "ask"（聞く）・"never"（送らない）・""（送ってよい）。選ぶまでは、前のとおり ""。"""
    held = _read().get("outside")
    found = _outside(_Ways(), held) if isinstance(held, dict) else ""
    return "" if found == "auto" else found


def view() -> dict[str, Any]:
    held, ways = _read(), _Ways()
    return {"wake": wake() or _shown_wake(), "outside": _outside(ways, held.get("outside")),
            "chosen": {"wake": wake() is not None, "outside": isinstance(held.get("outside"), dict)},
            "wake_limit": policy.DAILY_LIMIT, "outside_available": ways.available, "outside_limit": ways.limit}


def choose(*, wake: str | None = None, outside: str | None = None) -> dict[str, Any]:
    """渡した設定だけを選ぶ。通らなければ何も変えずに PrefError。"""
    with _lock:
        held = _read()
        if outside is not None:
            held["outside"] = _choose_outside(outside, held.get("outside"))
        if wake is not None:
            held["wake"] = wake
        store.put_raw(_KEY, held)
    return view()


def _choose_outside(value: str, held: Any) -> dict[str, Any]:
    ways = _Ways()
    before = held.get("before") if isinstance(held, dict) else None
    if value == "never":
        if ways.open:
            before = {"runpod": ways.runpod, "cloud": ways.egress if ways.cloud else []}
            if ways.runpod:
                runpod.update_settings(auto_enabled=False)
            if ways.cloud:
                cloud.save_egress(dict.fromkeys(ways.egress, False))
        return {"ask": True, **({"before": before} if before else {})}      # この後に別の画面で開けても、聞かずには送らない
    if not ways.available:
        raise PrefError("家の外の AI の鍵がありません。先に鍵を入れてください", RUNPOD_AT)
    opened = ways if ways.open else _reopening(ways, before)
    if value == "auto":
        _limited(ways, opened)
    if not ways.open:
        if opened["runpod"]:
            runpod.update_settings(auto_enabled=True)
        if opened["cloud"]:
            cloud.save_egress(dict.fromkeys(opened["cloud"], True))
    return {"ask": value == "ask"}


def _reopening(ways: _Ways, before: Any) -> dict[str, Any]:
    """「使わない」から戻すときに開ける所。「使わない」にする前に許していた所まで。控えが無ければ、RunPod だけ（クラウドは、送る機能を人が選ぶ）。"""
    if isinstance(before, dict):
        found = {"runpod": bool(before.get("runpod")) and ways.runpod_key,
                 "cloud": [one for one in before.get("cloud") or [] if one in cloud.CALLERS] if ways.providers else []}
    else:
        found = {"runpod": ways.runpod_key, "cloud": []}
    if not found["runpod"] and not found["cloud"]:
        raise PrefError("外部のモデルへ送ってよい機能が、1 つも選ばれていません。先に選んでください", CLOUD_AT)
    return found


def _limited(ways: _Ways, opened: Any) -> None:
    """自動で使う所の全部に、上限があるか。"""
    uses_pod, uses_cloud = (ways.runpod, ways.cloud) if opened is ways else (opened["runpod"], bool(opened["cloud"]))
    if uses_pod and not runpod.settings()["daily_limit_usd"]:
        raise PrefError("「上限まで自動」には、RunPod の 1 日の上限が要ります", RUNPOD_AT)
    if uses_cloud and any(one["monthly_budget_usd"] <= 0 for one in ways.providers):
        raise PrefError("「上限まで自動」には、使うプロバイダの全部に、月の上限が要ります", CLOUD_AT)
