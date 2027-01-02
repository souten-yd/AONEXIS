"""ホームの要約 `GET /api/v1/home/summary`（ホームの作り直し 段 1・docs/design-home-redesign.md 5.2）。

ホームが別々に叩いていた API の中身を、**既存の関数を呼ぶだけ**で区画ごとに組み立てて 1 本で返す。新しい集め方・裏で回るループ・
新しい通信は無い。負荷を減らす仕組みはこのファイルの 3 つだけ:

1. 区画ごとの短い使い回し（キャッシュ。待機 / 動いている時で時間が変わる）。端末の間で共有し、出す時に権限で絞る。
   利用者ごとに違う区画（news・jobs）は鍵に利用者を含める。要対応の「閉じた印」は本人ごとに後から当てる（キャッシュに入れない）。
2. single-flight: 同じ鍵の計算が走っている間に来た要求は、その結果を待つ（同時に何台で開いても計算は 1 回）。
3. 重い読み取りは `asyncio.to_thread`（イベントループを止めない。AGENTS.md 絶対ルール 9）。

固まったディスクでは、ファイルに触るだけの呼び出しも返らない。1 つの区画が止まってもホーム全体を止めないよう、区画ごとに待つ時間を区切る:
間に合わなければ前の値を出し（応答の `stale` に名前、`stale_at` に取った時刻）、無ければその区画を抜く（`errors`）。前の値から作った区画にも同じ印を付ける。返らない計算は走らせたまま、同じ物をもう 1 本は出さない。

誰も見ていなければ何も計算しない（読まれた時だけ計算する）。応答は ETag（本文の hash）と `Cache-Control: private, no-cache` で、
`If-None-Match` が合えば 304。毎回変わる値（稼働時間・時刻）は本文に入れない（起動時刻 `host.boot_time` を渡し、端末で数える）。
区画ごとの計算の回数・所要時間・使い回しの回数を数え、負荷の記録（`home.<区画>.*`）と診断（`diagnose()`）へ出す。
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from app.models import User
from app.security.deps import get_current_user, user_permissions

router = APIRouter(prefix="/home", tags=["home"])
logger = logging.getLogger("control_deck.home.summary")

SLOW_SECONDS = 1.0          # 区画の計算がこれを超えたら遅い（診断）
WINDOW_SECONDS = 60.0       # 計算回数を数える窓（診断）
DIAG_WINDOW_SECONDS = 300.0  # 遅さを見る窓（診断）
_PRUNE_ABOVE = 200          # キャッシュの項目がこれを超えたら、期限切れを掃除する
SECTION_SECONDS = 4.0       # 1 つの区画を待つ秒（ほかの区画の中から読むときは、その半分）
MAX_STUCK = 6               # 間に合わないまま残っている計算の上限。超えたら新しい計算を始めない（スレッドを使い切らない）
_BALANCE_TTL = 300.0        # OpenRouter の残高（外部への問い合わせ）は 5 分使い回す


def _now() -> float:
    return time.monotonic()


# ---------------------------------------------------------------- 区画の定義


@dataclass(frozen=True)
class Section:
    name: str
    perm: str | None                         # 出す時に要る権限（None は、ログインしていれば誰でも）
    ttl_idle: float                          # 待機中の使い回しの秒数（0 は使い回さない）
    ttl_busy: float                          # 動いている時の秒数
    per_user: bool = False                   # 利用者ごとに中身が違う（鍵に利用者を含める）
    expose: bool = True                      # 応答に出す区画か（False は他の区画が内部で使うだけ）
    revision: Callable[[], Any] | None = None  # 値が変わったら使い回しをやめる印（add-on の版の番号）
    max_age: float | None = None             # revision が同じでも、この秒数で作り直す


SECTIONS: dict[str, Section] = {s.name: s for s in (
    Section("runtimes", "workflows.run", 10, 5),
    Section("apps", "apps.view", 15, 15),
    Section("attention", None, 15, 15),
    Section("jobs", "workflows.run", 15, 5, per_user=True),
    Section("cloud", "settings.manage", 15, 5),
    Section("news", None, 60, 60, per_user=True),
    Section("addons", None, 300, 300, revision=lambda: _addon_revision(), max_age=300),
    Section("host", "system.view", 0, 0),
    Section("machines", "system.view", 10, 5),
    Section("work", "workflows.run", 10, 5, per_user=True),
    Section("machine_uses", "system.view", 20, 20, expose=False),          # この機械の使用中の理由（OS にも聞くので、長めに使い回す）
    Section("cloud_balance", "settings.manage", _BALANCE_TTL, _BALANCE_TTL, expose=False),
)}


def _addon_revision() -> int:
    from app.addons import registry

    return registry.revision_nowait()


# ---------------------------------------------------------------- 計数（負荷の記録・診断）


class _Stats:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        # 区画 -> (終わった時刻, 鍵, 所要秒) の最近の計算
        self.computes: dict[str, deque] = {}
        self.totals: dict[str, dict[str, float]] = {}
        # 負荷の記録へ渡す、まだ渡していない分
        self.pending_counts: dict[str, int] = {}
        self.pending_ms: list[tuple[str, float]] = []

    def computed(self, section: str, key: str, seconds: float) -> None:
        with self.lock:
            now = _now()
            rows = self.computes.setdefault(section, deque(maxlen=2000))
            rows.append((now, key, seconds))
            total = self.totals.setdefault(section, {"computes": 0, "reused": 0, "seconds": 0.0, "max_seconds": 0.0})
            total["computes"] += 1
            total["seconds"] += seconds
            total["max_seconds"] = max(total["max_seconds"], seconds)
            self.pending_counts[f"home.{section}.computes"] = self.pending_counts.get(f"home.{section}.computes", 0) + 1
            self.pending_ms.append((f"home.{section}.compute_ms", seconds * 1000))

    def reused(self, section: str) -> None:
        with self.lock:
            total = self.totals.setdefault(section, {"computes": 0, "reused": 0, "seconds": 0.0, "max_seconds": 0.0})
            total["reused"] += 1
            self.pending_counts[f"home.{section}.reused"] = self.pending_counts.get(f"home.{section}.reused", 0) + 1

    def drain(self) -> tuple[dict[str, int], list[tuple[str, float]]]:
        with self.lock:
            counts, ms = self.pending_counts, self.pending_ms
            self.pending_counts, self.pending_ms = {}, []
        return counts, ms


_stats = _Stats()


def drain_load_metrics() -> tuple[dict[str, int], list[tuple[str, float]]]:
    """負荷の記録（`diagnostics/load.py`）が 1 分ごとに取りに来る。（回数の差分, 計算ごとの ms）。"""
    return _stats.drain()


def stats_snapshot() -> dict[str, dict]:
    """区画ごとの累計（計算・使い回し・平均秒・最大秒）。診断の画面・試験用。"""
    with _stats.lock:
        return {name: {"computes": int(t["computes"]), "reused": int(t["reused"]),
                       "avg_seconds": round(t["seconds"] / t["computes"], 4) if t["computes"] else 0.0,
                       "max_seconds": round(t["max_seconds"], 4)} for name, t in _stats.totals.items()}


def diagnose() -> tuple[bool | str, str]:
    """診断（selftest）の項目: 区画の計算が遅い・使い回しが効いていない（1 分の計算回数が上限を超えた）。
    読まれていない間は何も計算しないので、計算の記録が無ければ「まだ使われていません」で正常。"""
    now = _now()
    slow: list[str] = []
    over: list[str] = []
    seen = 0
    with _stats.lock:
        for name, rows in _stats.computes.items():
            section = SECTIONS.get(name)
            if section is None:
                continue
            recent = [r for r in rows if now - r[0] <= DIAG_WINDOW_SECONDS]
            if not recent:
                continue
            seen += 1
            worst = max(r[2] for r in recent)
            if worst > SLOW_SECONDS:
                slow.append(f"{name} {worst:.1f} 秒")
            minute = [r for r in recent if now - r[0] <= WINDOW_SECONDS]
            ttl = min(section.ttl_idle, section.ttl_busy)
            if ttl > 0 and minute:
                keys = len({r[1] for r in minute})
                limit = keys * (int(WINDOW_SECONDS // ttl) + 1)
                if len(minute) > limit:
                    over.append(f"{name} {len(minute)} 回/分（上限 {limit}）")
    hung = _hung()
    if not seen and not hung:
        return True, "要約はまだ使われていません"
    problems = ["読み取りが返らない（ディスクが固まっているおそれ）: " + "、".join(hung)] if hung else []
    if slow:
        problems.append("計算が遅い: " + "、".join(slow))
    if over:
        problems.append("使い回しが効いていない: " + "、".join(over))
    if problems:
        return "warn", " / ".join(problems)
    return True, f"{seen} 区画が正常（計算は {SLOW_SECONDS:.0f} 秒以内・使い回し有効）"


# ---------------------------------------------------------------- 使い回しと single-flight

# 鍵 -> (期限, 値, 作った時刻, revision)。端末の間で共有する。
_cache: dict[tuple[str, int | None], tuple[float, Any, float, Any]] = {}
_taken: dict[tuple[str, int | None], tuple[int, int | None]] = {}          # 鍵 -> (値を取った時刻, 元にした古い区画の時刻。古い物から作っていなければ None・時刻が分からなければ 0)
_borrowed: contextvars.ContextVar[dict[str, int] | None] = contextvars.ContextVar("home_summary_borrowed", default=None)          # いまの計算が使った、古い区画 -> 取った時刻
_inflight: dict[tuple[str, int | None], asyncio.Task] = {}
_began: dict[tuple[str, int | None], float] = {}          # 走っている計算が始まった時刻


class Unread(Exception):
    """区画を時間内に読めず、前の値も無い。"""


def reset() -> None:
    """使い回しと計数を空にする（試験用）。"""
    _cache.clear()
    _taken.clear()
    _inflight.clear()
    _began.clear()
    _stats.reset()


def _is_busy(name: str, value: Any) -> bool:
    """「動いている時」の判定は区画の結果そのもの（busy の並列がある・実行中のジョブがある・実行中の呼び出しがある）。"""
    if not isinstance(value, dict):
        return False
    if name == "runtimes":
        return any(int(e.get("busy") or 0) > 0 for e in value.get("endpoints", []))
    if name == "jobs":
        return int(value.get("running") or 0) > 0
    if name == "cloud":
        return bool(value.get("running"))
    if name == "machines":
        # 間隔を縮めるのは AONEXIS の仕事（使用中の並列・借りている仕事）と、起こしている間だけ。外の CPU・GPU の仕事だけでは縮めない
        return any(item.get("ours") or item["state"] == "waking" for item in value.get("items", []))
    if name == "work":
        return bool(value.get("running") or value.get("waiting"))
    return False


def _prune(now: float) -> None:
    if len(_cache) <= _PRUNE_ABOVE:
        return
    for key in [k for k, (expires, *_rest) in _cache.items() if expires <= now]:
        _cache.pop(key, None)
        _taken.pop(key, None)


async def _get(name: str, user: User | None, *, wait: float = SECTION_SECONDS / 2, stale: dict[str, int] | None = None) -> Any:
    """区画の値。wait 秒で読めなければ前の値、それも無ければ Unread。古い値（前の値・古い区画から作った値）なら、stale に名前と取った時刻を入れる
    （区画の計算の中から呼んだときは、その区画も古いと覚える）。"""
    section = SECTIONS[name]
    stale = _borrowed.get() if stale is None else stale
    key = (name, user.id if (section.per_user and user is not None) else None)
    now = _now()
    hit = _cache.get(key)
    if hit is not None and section.ttl_idle > 0:
        expires, value, made, revision = hit
        fresh = now < expires
        if fresh and section.revision is not None:
            fresh = revision == section.revision() and (section.max_age is None or now - made < section.max_age)
        if fresh:
            _stats.reused(name)
            _mark(key, stale)
            return value
    task = _inflight.get(key)
    left = min(wait, SECTION_SECONDS - (time.monotonic() - _began[key])) if task is not None else wait
    if left <= 0 or task is None and len(_hung()) >= MAX_STUCK:          # 返らない計算を、読むたびに待たない
        return _last(key, hit, stale)
    if task is None:
        task = asyncio.ensure_future(_compute(section, key, user))
        _inflight[key], _began[key] = task, time.monotonic()
        task.add_done_callback(lambda t, k=key: _finished(k, t))
    else:
        _stats.reused(name)   # 走っている計算の結果を受け取る（同じ計算を始めない）
    done, _ = await asyncio.wait({task}, timeout=left)          # 待つのをやめても、計算は続く（次の要求が結果を使う）
    if done:
        value = task.result()
        _mark(key, stale)
        return value
    logger.warning("要約の区画 %s が %.1f 秒で返りません", name, left)
    return _last(key, hit, stale)


def _hung() -> list[str]:
    """待つ時間を過ぎても返らない計算の区画。"""
    now = time.monotonic()
    return sorted(key[0] for key, at in _began.items() if now - at >= SECTION_SECONDS)


def _mark(key: tuple[str, int | None], stale: dict[str, int] | None) -> None:
    """この区画の値が、古い区画から作った物なら、stale に入れる。"""
    source = _taken.get(key, (0, None))[1]
    if stale is not None and source is not None:
        stale[key[0]] = source


def _last(key: tuple[str, int | None], hit: tuple | None, stale: dict[str, int] | None) -> Any:
    if stale is not None and (hit is not None or _borrowed.get() is stale):          # 計算の中から読めなかったときは、値が無くても「欠けた物から作った」と覚える
        at, source = _taken.get(key, (0, None))
        stale[key[0]] = at if source is None else source
    if hit is None:
        raise Unread(f"{key[0]} を時間内に読めませんでした")
    return hit[1]


def _finished(key: tuple[str, int | None], task: asyncio.Task) -> None:
    if _inflight.get(key) is task:
        _inflight.pop(key, None)
        _began.pop(key, None)
    if not task.cancelled():
        task.exception()   # 待つ人が居なくなっても「取り出されなかった例外」の警告を出さない


async def _compute(section: Section, key: tuple[str, int | None], user: User | None) -> Any:
    started, old = time.monotonic(), {}
    _borrowed.set(old)          # この計算だけの控え（計算は 1 つずつ別の task で走る）
    value = await _COMPUTE[section.name](user)
    _taken[key] = (int(time.time()), min(old.values()) if old else None)
    seconds = time.monotonic() - started
    _stats.computed(section.name, f"{key[0]}:{key[1]}", seconds)
    if section.ttl_idle > 0:
        now = _now()
        ttl = section.ttl_busy if _is_busy(section.name, value) else section.ttl_idle
        revision = section.revision() if section.revision is not None else None
        _cache[key] = (now + ttl, value, now, revision)
        _prune(now)
    return value


# ---------------------------------------------------------------- 区画の中身（既存の関数を呼ぶだけ）


async def _runtimes(user: User | None) -> dict:
    from app.models_mgmt import capacity

    return await capacity.snapshot()


def _apps_sync() -> dict:
    from sqlalchemy import select

    from app.alerts import home_notice
    from app.applications import service as apps
    from app.database import SessionLocal
    from app.models import ManagedApplication

    items: list[dict] = []
    with SessionLocal() as db:
        for a in db.execute(select(ManagedApplication).order_by(ManagedApplication.name)).scalars().all():
            try:
                # 健康確認は覚えた値（health.cached）を読むだけで軽い。入れないと DEGRADED が RUNNING に見える（段 2 のレビュー）
                runtime = apps.runtime_info(a, include_health=True)
            except Exception:  # noqa: BLE001 - 1 つの取得失敗で全体を止めない
                continue
            items.append({
                "id": a.id, "name": a.name, "application_type": a.application_type, "status": runtime.status,
                "web_port": a.web_port, "url": a.url, "started_at": runtime.started_at,
                "listening_ports": list(runtime.listening_ports or []),
                "icon_path": (f"/api/v1/apps/{a.id}/icon?v={int(a.updated_at.timestamp())}" if a.icon_path else None),
                "updated_at": home_notice._ts(a.updated_at),   # 要対応の「新しさ」と同じ数え方（naive は UTC）
            })
    return {"total": len(items), "running": sum(1 for i in items if i["status"] in ("RUNNING", "DEGRADED")),
            "degraded": sum(1 for i in items if i["status"] == "DEGRADED"),
            "failed": sum(1 for i in items if i["status"] == "FAILED"), "items": items}


async def _apps(user: User | None) -> dict:
    return await asyncio.to_thread(_apps_sync)


def _attention_sync(app_states: list[dict]) -> list[dict]:
    from app.alerts import home_notice
    from app.database import SessionLocal

    with SessionLocal() as db:
        return home_notice._collect(db, None, lambda perm: True, app_states=app_states)


async def _attention(user: User | None) -> list[dict]:
    """要対応の元の一覧（全権限ぶん・本人の閉じた印を当てる前）。アプリの状態は `apps` 区画の結果を使う（2 巡目をやめる）。"""
    apps = await _get("apps", None)
    return await asyncio.to_thread(_attention_sync, apps["items"])


async def _jobs(user: User | None) -> dict:
    from app.jobs import router as jobs_router

    items = sorted([row for kind in HOME_JOB_KINDS for row in await jobs_router.listing(kind, 20, user.id)], key=lambda row: row.get("created_at") or 0, reverse=True)[:20]
    if "settings.manage" in user_permissions(user):          # だれの Job でもない物は、管理者にだけ見せる
        items = [*await asyncio.to_thread(_not_jobs), *items]
    return {"items": items, "running": sum(1 for j in items if j.get("status") in ("queued", "running"))}


def _not_jobs() -> list[dict]:
    """この人の Job ではない、いま動いている仕事を Job と同じ形で: 端末やチームが機械へ配ったコマンドと、ほかの機械から頼まれた物。"""
    from app.addons import lending
    from app.work import uses

    return [*uses.going(), *({"id": f"lent:{row['id']}", "kind": "lent", "title": row["title"], "status": "running", "error": "", "created_at": row["since"], "finished_at": None,
                              "progress": {"status": f"{row['name']} から · {row['what']}", "completed": None, "total": None}} for row in lending.going())]


AGENT_TOOL_KIND_PREFIX = "addon.agent_tool."   # frontend/src/api/addonTools.ts と同じ
HOME_JOB_KINDS = (AGENT_TOOL_KIND_PREFIX, "work.run")      # Add-on の道具と、機械へ配ったコマンド（work/uses.py の KIND）


async def _cloud(user: User | None) -> dict:
    from app.models_mgmt import cloud

    return await cloud.summary_for_home()


async def _cloud_balance(user: User | None) -> dict | None:
    """OpenRouter の残高（既存の `cloud.account`・外部への問い合わせは 5 分に 1 回まで）。キーが無い・失敗は None。"""
    from app.models_mgmt import cloud

    try:
        data = await cloud.account("openrouter")
    except Exception:  # noqa: BLE001 - 残高が取れなくても要約は返す
        return None
    return data if isinstance(data, dict) and data.get("supported") else None


def _news_sync(user_id: int) -> dict:
    from app.news import digest, store
    from app.news.db import session

    with session() as db:
        return {"digests": digest.latest(db),
                "items": store.list_items(db, user_id, view="recommended", limit=NEWS_ITEMS)["items"]}


NEWS_ITEMS = 4


async def _news(user: User | None) -> dict:
    return await asyncio.to_thread(_news_sync, user.id)


async def _addons(user: User | None) -> dict:
    from app.addons import registry

    payload = await asyncio.to_thread(registry.effective_for_permissions, set())
    return {"revision": payload["revision"],
            "items": [{"id": a["id"], "name": a["name"], "state": a["state"],
                       "pending": len(a.get("pending_capabilities") or [])} for a in payload["addons"]]}


async def _host(user: User | None) -> dict:
    import psutil

    # 稼働時間のような毎回変わる値は入れない（ETag が毎回変わる）。起動時刻を渡し、端末で数える。
    from app.server_mode import service as server_mode

    state = await asyncio.to_thread(server_mode.read_state)
    return {"boot_time": int(psutil.boot_time()), "server_mode": bool(state.get("enabled"))}


async def _machine_uses(user: User | None) -> list[str]:
    from app.models_mgmt import node_status

    return await asyncio.to_thread(node_status.in_use)


async def _machines(user: User | None) -> dict:
    from app.home import machines

    try:
        uses = await _get("machine_uses", None)
    except Exception:  # noqa: BLE001 - 使用中の理由が読めなくても、機械の様子は出す
        logger.warning("この機械の使用中の理由を読めません", exc_info=True)
        uses = []
    return await asyncio.to_thread(machines.collect, uses)


async def _work(user: User | None) -> dict:
    from app.home import work

    return await asyncio.to_thread(work.collect, user.id, admin="settings.manage" in user_permissions(user))


_COMPUTE: dict[str, Callable[[User | None], Awaitable[Any]]] = {
    "runtimes": _runtimes, "apps": _apps, "attention": _attention, "jobs": _jobs, "cloud": _cloud,
    "cloud_balance": _cloud_balance, "news": _news, "addons": _addons, "host": _host,
    "machines": _machines, "work": _work, "machine_uses": _machine_uses,
}

# 要対応の行ごとの権限（元の権限のとおり。`home_notice._collect` の印と同じ）。ここに無い種類は管理者だけに出す。
# 載せ忘れた種類を黙って落とすと、知らせるべき物が誰にも見えない（2026-12-23、拡張機能とスキルの行がホームに出ていなかった）。
_ATTENTION_PERM = {"alert": "system.view", "app": "apps.view", "nexarch": "terminal.use"}
_ATTENTION_DEFAULT = "settings.manage"


# ---------------------------------------------------------------- 組み立て


async def build(user: User) -> dict:
    """利用者の権限で見える区画だけを組み立てる。計算は区画ごとに使い回され、同時の要求では 1 回になる。"""
    perms = user_permissions(user)
    wanted = [s for s in SECTIONS.values() if s.expose and (s.perm is None or s.perm in perms)]
    stale: dict[str, int] = {}
    results = await asyncio.gather(*(_get(s.name, user, wait=SECTION_SECONDS, stale=stale) for s in wanted), return_exceptions=True)
    sections: dict[str, Any] = {}
    errors: list[str] = []
    for s, value in zip(wanted, results, strict=True):
        if isinstance(value, Unread):
            errors.append(s.name)          # 読むたびに来るので、記録は計算の側に任せる
        elif isinstance(value, BaseException):
            logger.warning("要約の区画 %s を作れませんでした: %s", s.name, type(value).__name__, exc_info=value)
            errors.append(s.name)
        else:
            sections[s.name] = value
    if "attention" in sections:
        sections["attention"] = await asyncio.to_thread(_attention_for, user, perms, sections["attention"])
    if "cloud" in sections:
        try:
            balance = await _get("cloud_balance", user)
        except Exception:  # noqa: BLE001
            balance = None
        sections["cloud"] = {**sections["cloud"], "account": balance}
    busy = any(_is_busy(n, v) for n, v in sections.items())
    body: dict[str, Any] = {"busy": busy, "sections": sections}
    if errors:
        body["errors"] = sorted(errors)
    if stale:
        body["stale"] = sorted(stale)
        body["stale_at"] = {name: at for name, at in sorted(stale.items()) if at}          # 取った時刻が分からない物は入れない
    return body


def _attention_for(user: User, perms: set[str], items: list[dict]) -> dict:
    from app.alerts import home_notice

    mine = [i for i in items if _ATTENTION_PERM.get(str(i["key"]).split(":", 1)[0], _ATTENTION_DEFAULT) in perms]
    return home_notice.finalize(user, mine)


def etag_of(body: dict) -> str:
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    return '"' + hashlib.sha256(raw).hexdigest()[:32] + '"'


def _matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    if header.strip() == "*":
        return True
    candidates = {c.strip().removeprefix("W/") for c in header.split(",")}
    return etag in candidates


@router.get("/summary")
async def home_summary(request: Request, user: User = Depends(get_current_user)):
    body = await build(user)
    etag = etag_of(body)
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    if _matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    return JSONResponse(body, headers=headers)
