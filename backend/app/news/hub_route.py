"""複数の Noesis（QNAP の正本・推論 PC の写し）の使い分け: 役割を読む・読む先を選ぶ・遅いときだけ両方へ投げる（ヘッジ）・経路ごとの時間を受け身で記録する。

2026-12-01 利用者「複数の Noesis サーバー接続できるようにする話」。評価（~/ControlDeck-評価/2026-12-01-検索の経路の選び方と評価の環境.md）の結論をそのまま規則にした。
Noesis 側の仕組みは Noesis の docs/REPLICATION.md（正本と写し・世代 epoch・cluster_id・`GET /replication/status`）。

## 規則
- **書く・仕事を借りる（hub_jobs）・鍵を渡す・差分の同期（hub_sync の /changes）は正本へ**（hub_link.call の既定。pick_primary）。正本 = 同じ組（cluster_id）の中の role=primary で世代（epoch）が最も高いもの。
  正本が落ちて写しが昇格すると（epoch が上がる）、次の `refresh()` で役割を読み直し、**自動で新しい正本へ書く**。
- **読む（noesis_search・noesis_read・noesis_changes・hub_expand・影の読み）は `read()`**: 同じ機械（127.0.0.1・この PC の LAN の住所）の写しで、遅れ（正本の latest − 写しの latest）が上限内なら写し。
  遅れが大きい・届かない・写しの役割が読めない・手元が**続けて遅い**ときは正本。遅いとき**だけ**、先に選んだ側が待ち時間（その経路の p95 を基準）を過ぎても返らなければ、もう一方へも投げ、先に返った方を採る（ヘッジ。**読むだけ**の要求だけ。書く要求では使わない）。
- **別の組（cluster_id が違う）は別の情報源**: `read_other_groups()` で並べて読む（検索の結果を合わせる）だけ。書かない・仕事を借りない・同期しない（hub_link.pick_primary は最初の組だけを正本の候補にする）。
- 経路ごとの実際の時間は、通信のたびに hub_link.call が `observe` へ渡す値を**受け身で**記録するだけ（指数移動平均 EMA・直近 50 件の p95・失敗・続けて遅い回数）。確かめのための通信を増やさない
  （役割・世代・遅れの読み取りは 60 秒に 1 回、/health と /replication/status の 2 本だけ。見張りの tick と、古いときの読み取り）。
- 通信の道は増やさない: 呼ぶのは常に hub_link.call（ルートマップ ext-news-hub-link）。ここは「どの宛先へ呼ぶか」を決めるだけ。

## 診断
`snapshot()`（画面・診断）・`diagnose()`（selftest）・`drain_load_metrics()`（負荷の記録が 1 分ごとに取る: 回数・経路ごとの ms）。
"""
from __future__ import annotations

import concurrent.futures as cf
import fcntl
import ipaddress
import logging
import socket
import struct
import threading
import time
from collections import deque
from urllib.parse import urlsplit

from app.latency_stats import RING, Stat  # noqa: F401 - 経路ごとの時間の部品は共通（models_mgmt/nodes.py も使う）
from app.news import hub_link

logger = logging.getLogger("control_deck.news.hub_route")

STALE_SECONDS = 60.0         # 役割・世代・遅れを読み直す間隔
PROBE_TIMEOUT = 2.0
LAG_MAX = 5000               # 写しが許される遅れ（latest の差。repl_log の行数。分析の集計の作り直し 1 回で約 2 万行増えるので、これを超えたら正本を読む）
SLOW_MS = 1500.0             # これを超える読みは「遅い」
SLOW_STREAK = 3              # 続けて遅い回数。超えたら手元の写しをやめて正本を既定にする
HEDGE_MIN, HEDGE_MAX = 0.3, 2.0   # ヘッジを出すまでの待ち（秒）。その経路の p95 を基準にこの範囲へ収める
_SIOCGIFADDR = 0x8915
_lock = threading.RLock()


# ---- 経路ごとの時間（受け身の記録） ----

_stats: dict[str, Stat] = {}
_counters = {"reads": 0, "writes": 0, "hedges": 0, "fallbacks": 0}
_pending_counts: dict[str, int] = {}
_pending_ms: list[tuple[str, float]] = []
_decisions: deque[dict] = deque(maxlen=100)
_refreshing = threading.Event()
_pool = cf.ThreadPoolExecutor(max_workers=4, thread_name_prefix="hub-route")


def _stat(link_id: str) -> Stat:
    with _lock:
        return _stats.setdefault(link_id, Stat())


def _is_read(method: str, path: str) -> bool:
    return method.upper() == "GET" or path.startswith(("/retrieve/", "/knowledge/search", "/things/context", "/metrics/"))


def _observe(link_id: str, method: str, path: str, ms: float, status: int) -> None:
    """hub_link.call が毎回呼ぶ。時間・失敗・続けて遅い回数を記録するだけ（通信は足さない）。"""
    read = _is_read(method, path)
    with _lock:
        st = _stat(link_id)
        failed = st.observe(ms, status, slow_ms=SLOW_MS, count_slow=read)
        key = "read" if read else "write"
        _counters["reads" if read else "writes"] += 1
        _pending_counts[f"noesis.{key}s"] = _pending_counts.get(f"noesis.{key}s", 0) + 1
        if not failed:
            _pending_ms.append((f"noesis.{key}_ms.{link_id}", ms))
        if failed:
            _pending_counts["noesis.errors"] = _pending_counts.get("noesis.errors", 0) + 1


hub_link.observe = _observe


def drain_load_metrics() -> tuple[dict[str, int], list[tuple[str, float]]]:
    """負荷の記録（diagnostics/load.py）が 1 分ごとに取りに来る。（回数の差分, 通信ごとの ms）。"""
    with _lock:
        counts, ms = dict(_pending_counts), list(_pending_ms)
        _pending_counts.clear()
        _pending_ms.clear()
    return counts, ms


# ---- 同じ機械か ----

_local_cache: tuple[float, set[str]] = (0.0, set())


def local_addresses() -> set[str]:
    """この機械の IPv4 の住所（ループバック＋各インターフェース。Linux の ioctl）。60 秒使い回す。"""
    global _local_cache
    now = time.monotonic()
    if now - _local_cache[0] < 60 and _local_cache[1]:
        return _local_cache[1]
    found = {"127.0.0.1", "::1", "localhost"}
    try:
        names = [n for _, n in socket.if_nameindex()]
    except OSError:
        names = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for name in names:
            try:
                packed = fcntl.ioctl(sock.fileno(), _SIOCGIFADDR, struct.pack("256s", name[:15].encode()))
            except OSError:
                continue
            found.add(socket.inet_ntoa(packed[20:24]))
    _local_cache = (now, found)
    return found


def is_local(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    if host in local_addresses():
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# ---- 役割・世代・遅れを読む ----

def probe(link: dict) -> None:
    """1 台の /health（版・機械）と /replication/status（役割・世代・組・latest）を読んで保存する。読めなければ届かない印を付けるだけ（役割は前のまま）。
    status が 401/403/404（鍵の区分で読めない・古い Noesis）のときは役割を読めないので、役割は触らない＝従来どおり 1 台の正本として扱う。"""
    if not hub_link.ready(link):
        return
    link_id, url = link["id"], link["url"]
    fields: dict = {"probed_at": hub_link.now_iso()}
    try:
        health = hub_link.call("GET", "/health", url=url, token="", timeout=PROBE_TIMEOUT, link_id=link_id)
        if isinstance(health, dict):
            fields.update(version=str(health.get("version") or "")[:30], platform=str(health.get("platform") or "")[:30])
        fields.update(reachable_now=True, probe_error="")
    except hub_link.HubError as exc:
        _write_probe(link_id, {**fields, "reachable_now": False, "probe_error": exc.message[:200]})
        return
    try:
        status = hub_link.call("GET", "/replication/status", link_id=link_id, timeout=PROBE_TIMEOUT)
        if isinstance(status, dict):
            role = str(status.get("role") or "")
            fields.update(role=role if role in ("primary", "replica", "none") else "", epoch=_int(status.get("epoch")), cluster_id=str(status.get("cluster_id") or "")[:80],
                          remote_latest=_int(status.get("latest")),
                          remote_applied=_int(status["applied_seq"]) if status.get("applied_seq") is not None else None)
    except hub_link.HubError as exc:
        if exc.status not in (401, 403, 404, 405, 422):
            fields.update(reachable_now=False, probe_error=exc.message[:200])
    _write_probe(link_id, fields)
    try:      # 画面の URL を知らせる（Noesis の「たずねる」の行き先。変わったときだけ・失敗は次の機会へ）
        hub_link.send_ui_url(link_id)
    except Exception:  # noqa: BLE001
        logger.debug("画面の URL の通知に失敗しました", exc_info=True)


def _int(value: object) -> int:
    try:
        return max(0, int(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0



def replica_lag(primary: dict, replica: dict) -> int | None:
    """写しの遅れ（正本の番号で何件）。写しの latest は手元の記録の番号で正本とは別の数え方なので使わない。
    写しの applied_seq（Noesis 0.2.13〜）があるときだけ「正本の latest − 写しの applied_seq」。無ければ分からない（None）。
    2026-12-02: latest どうしを引き算して、実際には無い 2,063,856 件の遅れを出していた。"""
    applied = replica.get("remote_applied")
    if applied is None:
        return None
    return max(0, int(primary.get("remote_latest") or 0) - int(applied))

def _write_probe(link_id: str, fields: dict) -> None:
    try:
        hub_link.update(lambda s: s.update(fields), link_id)
    except Exception:  # noqa: BLE001
        logger.debug("つなぎ先の役割の保存に失敗しました", exc_info=True)


def _is_stale(link: dict) -> bool:
    at = hub_link._parse_iso(link.get("probed_at"))  # noqa: SLF001
    if at is None:
        return True
    return time.time() - at > STALE_SECONDS


def refresh(force: bool = False) -> int:
    """古い（60 秒以上）つなぎ先の役割・世代・遅れを読み直す。読み直した台数を返す。同期の関数（thread から呼ぶ）。"""
    count = 0
    for link in hub_link.load_links():
        if hub_link.ready(link) and (force or _is_stale(link)):
            probe(link)
            count += 1
    return count


def _refresh_in_background() -> None:
    if _refreshing.is_set():
        return
    _refreshing.set()

    def run() -> None:
        try:
            refresh()
        except Exception:  # noqa: BLE001
            logger.debug("つなぎ先の読み直しに失敗しました", exc_info=True)
        finally:
            _refreshing.clear()

    threading.Thread(target=run, name="hub-route-refresh", daemon=True).start()


# ---- 組と読む先 ----

def groups(links: list[dict] | None = None) -> list[list[dict]]:
    """つないで確かめた（verified）つなぎ先を組（cluster_id）ごとに。最初の組が「正本の組」。組の分からないもの（旧い Noesis・役割が読めない）は 1 台ずつ別の組。"""
    ready_links = [s for s in (links if links is not None else hub_link.load_links()) if hub_link.ready(s)]
    out: dict[str, list[dict]] = {}
    for s in ready_links:
        out.setdefault(s["cluster_id"] or f"solo:{s['id']}", []).append(s)
    # 組が分からない最初の 1 台と、同じ URL の機械の 2 台目のように、cluster_id の無い台は別の組のまま（勝手に束ねない）
    return list(out.values())


def read_order(group: list[dict]) -> tuple[list[dict], str]:
    """1 つの組の中の読む順（先頭が既定）と理由。写しを先にするのは: 役割が replica・届く・遅れが上限内・（同じ機械、または正本より遅くない）・続けて遅くない、のとき。"""
    primary = hub_link.pick_primary(group)
    if primary is None:
        return [], "no_primary"
    others = [s for s in group if s["id"] != primary["id"]]
    ordered = [primary]
    reason = "primary"
    best: dict | None = None
    for s in others:
        if s["role"] != "replica" or s["reachable_now"] is False:
            continue
        lag = replica_lag(primary, s)
        if lag is not None and lag > LAG_MAX:
            reason = "replica_lagging"
            continue
        st = _stat(s["id"])
        if st.slow_streak >= SLOW_STREAK:
            reason = "replica_slow"
            continue
        near = is_local(s["url"])
        pst = _stat(primary["id"])
        faster = st.ema is not None and pst.ema is not None and st.ema < pst.ema * 0.8
        if near or faster:
            best = s
            break
        reason = "replica_not_near"
    if best is not None:
        reason = "replica_near"
        ordered = [best, primary] + [s for s in others if s["id"] != best["id"] and s["role"] == "replica" and s["reachable_now"] is not False]
    elif primary["reachable_now"] is False:
        # 正本が届かない: 届く写しがあれば（遅れていても）先に読む。読めないよりよい
        alt = [s for s in others if s["role"] == "replica" and s["reachable_now"] is not False]
        if alt:
            ordered, reason = alt + [primary], "primary_down"
    return ordered, reason


def _hedge_after(link: dict) -> float:
    p95 = _stat(link["id"]).p95()
    base = (p95 / 1000.0) if p95 else HEDGE_MIN
    return max(HEDGE_MIN, min(HEDGE_MAX, base))


def _retryable(exc: hub_link.HubError) -> bool:
    return exc.status == 0 or exc.status >= 500


def _record_decision(**fields) -> None:
    with _lock:
        _decisions.append({"at": hub_link.now_iso(), **fields})


def _one(link: dict, method: str, path: str, kw: dict):
    return hub_link.call(method, path, link_id=link["id"], **kw)


def read(method: str, path: str, *, hedge: bool = True, source: str | None = None, **kw):
    """読むだけの要求を、規則（上の docstring）で選んだ Noesis へ。つなぎ先が 1 台（または組が分からない）なら従来どおり hub_link.call 1 本。
    source はつなぎ先の id（別の組を名指しで読む）。失敗は HubError（届かない・5xx のときだけ次の候補へ回す。404 などは回さない）。"""
    links = hub_link.load_links()
    grp = _group_for(links, source)
    if len(grp) <= 1:
        if source and grp:
            return hub_link.call(method, path, link_id=grp[0]["id"], **kw)
        return hub_link.call(method, path, **kw)
    if any(not s["probed_at"] for s in grp):
        refresh()                       # 初めて（役割を一度も読んでいない）ときだけ、ここで読む
        grp = _group_for(hub_link.load_links(), source)
    elif any(_is_stale(s) for s in grp):
        _refresh_in_background()
    ordered, reason = read_order(grp)
    if not ordered:
        return hub_link.call(method, path, **kw)
    with _lock:
        _stat(ordered[0]["id"]).chosen += 1
    started = time.monotonic()
    use_hedge = hedge and len(ordered) >= 2 and _is_read(method, path)
    if not use_hedge:
        return _sequential(ordered, method, path, kw, reason, started)
    return _hedged(ordered, method, path, kw, reason, started)


def _group_for(links: list[dict], source: str | None) -> list[dict]:
    gs = groups(links)
    if not gs:
        return []
    if source:
        for g in gs:
            if any(s["id"] == source for s in g):
                return g
        return []
    return gs[0]


def _sequential(ordered: list[dict], method: str, path: str, kw: dict, reason: str, started: float):
    last: hub_link.HubError | None = None
    for i, link in enumerate(ordered):
        try:
            data = _one(link, method, path, kw)
            _record_decision(path=path, chosen=link["id"], reason=reason, hedged=False, fallback=i > 0, ms=round((time.monotonic() - started) * 1000, 1))
            return data
        except hub_link.HubError as exc:
            last = exc
            if not _retryable(exc):
                raise
            with _lock:
                _counters["fallbacks"] += 1
    assert last is not None
    raise last


def _hedged(ordered: list[dict], method: str, path: str, kw: dict, reason: str, started: float):
    """先頭へ投げ、待ち（p95 基準）を過ぎても返らない（または失敗した）ときだけ 2 番目へも投げる。先に成功した方を採る。負けた方の結果は捨てる（読むだけなので副作用なし）。"""
    first, second = ordered[0], ordered[1]
    pending: dict[cf.Future, dict] = {_pool.submit(_one, first, method, path, kw): first}
    hedged = False
    errors: list[hub_link.HubError] = []
    deadline = time.monotonic() + _hedge_after(first)
    while pending:
        timeout = None if hedged else max(0.0, deadline - time.monotonic())
        done, _ = cf.wait(list(pending), timeout=timeout, return_when=cf.FIRST_COMPLETED)
        if not done:
            hedged = True
            with _lock:
                _counters["hedges"] += 1
                _pending_counts["noesis.hedges"] = _pending_counts.get("noesis.hedges", 0) + 1
            pending[_pool.submit(_one, second, method, path, kw)] = second
            continue
        for fut in done:
            link = pending.pop(fut)
            try:
                data = fut.result()
            except hub_link.HubError as exc:
                errors.append(exc)
                if not _retryable(exc):
                    raise
                if not hedged:       # 先頭が失敗したら、待たずに 2 番目へ
                    hedged = True
                    with _lock:
                        _counters["fallbacks"] += 1
                    pending[_pool.submit(_one, second, method, path, kw)] = second
                continue
            if hedged and link is second:
                with _lock:
                    _stat(second["id"]).hedge_wins += 1
            _record_decision(path=path, chosen=link["id"], reason=reason, hedged=hedged, fallback=False, ms=round((time.monotonic() - started) * 1000, 1))
            return data
    raise errors[-1] if errors else hub_link.HubError("ハブが答えませんでした")


def read_other_groups(method: str, path: str, **kw) -> list[tuple[dict, object, hub_link.HubError | None]]:
    """正本の組でない組（別の情報源）を 1 つずつ読む（検索の結果を並べて合わせるため）。[(その組の読む先, 応答, 失敗)]。書かない。"""
    out: list[tuple[dict, object, hub_link.HubError | None]] = []
    for g in groups()[1:]:
        ordered, _ = read_order(g)
        if not ordered:
            continue
        try:
            out.append((ordered[0], read(method, path, source=ordered[0]["id"], **kw), None))
        except hub_link.HubError as exc:
            out.append((ordered[0], None, exc))
    return out


def other_sources() -> list[dict]:
    """正本の組でないつなぎ先（読むだけ）。組ごとに読む先の 1 台。"""
    out = []
    for g in groups()[1:]:
        ordered, _ = read_order(g)
        if ordered:
            out.append(ordered[0])
    return out


# ---- 画面・診断 ----

def role_label(link: dict) -> str:
    return {"primary": "正本", "replica": "写し"}.get(link["role"], "単独")


def snapshot() -> dict:
    """画面・診断向け。つなぎ先ごとの役割・世代・遅れ・時間・選ばれた回数、直近の選択、回数。"""
    links = hub_link.load_links()
    primary = hub_link.pick_primary(links)
    gs = groups(links)
    main_ids = {s["id"] for s in gs[0]} if gs else set()
    rows = []
    for s in links:
        with _lock:
            st = _stat(s["id"]).view()
        lag = None
        if primary is not None and s["id"] != primary["id"] and s["role"] == "replica" and s["id"] in main_ids:
            lag = replica_lag(primary, s)
        rows.append({**hub_link.link_facts(s), "name": s["name"], "url": s["url"], "verified": bool(s["verified"]), "role_label": role_label(s),
                     "machine": {"linux": "Linux", "qnap": "QNAP"}.get(s["platform"].lower(), s["platform"] or ""), "is_primary": primary is not None and s["id"] == primary["id"],
                     "is_local": is_local(s["url"]), "lag": lag, "group": "main" if s["id"] in main_ids else "other", "stat": st})
    order, reason = ([], "")
    if gs:
        order, reason = read_order(gs[0])
    with _lock:
        counters, decisions = dict(_counters), list(_decisions)[-10:]
    return {"links": rows, "write_to": primary["id"] if primary else "", "read_first": order[0]["id"] if order else "", "read_reason": reason,
            "counters": counters, "decisions": decisions, "lag_max": LAG_MAX}


def diagnose() -> tuple[bool | str, str]:
    """診断（selftest）: 1 台だけなら何も言わない。2 台以上で、書く先が決まらない・写しが遅れている・届かない・手元が続けて遅い・別の組があることを知らせる。"""
    links = [s for s in hub_link.load_links() if hub_link.ready(s)]
    if len(links) <= 1:
        return True, "Noesis のつなぎ先は 1 台以下（複数の使い分けは働いていません）"
    snap = snapshot()
    warns = []
    for row in snap["links"]:
        if row["reachable"] is False:
            warns.append(f"{row['name']} に届きません（{row['probe_error'][:60]}）")
        elif row["lag"] is not None and row["lag"] > LAG_MAX:
            warns.append(f"{row['name']}（写し）が正本より {row['lag']} 件遅れています（読みは正本へ回しています）")
        elif row["stat"]["slow_streak"] >= SLOW_STREAK:
            warns.append(f"{row['name']} への読みが続けて遅いです（{row['stat']['last_ms']} ms）")
    if not snap["write_to"]:
        warns.append("書く先（正本）が決まりません")
    c = snap["counters"]
    text = f"つなぎ先 {len(links)} 台・書く先 {snap['write_to'] or '未定'}・読む既定 {snap['read_first'] or '未定'}（{snap['read_reason']}）・読み {c['reads']} 回・ヘッジ {c['hedges']} 回・次の候補へ回した {c['fallbacks']} 回"
    return ("warn", text + "。" + "。".join(warns)) if warns else (True, text)


def reset() -> None:
    """試験用: 記録を空に戻す。"""
    with _lock:
        _stats.clear()
        _decisions.clear()
        _pending_counts.clear()
        _pending_ms.clear()
        for k in _counters:
            _counters[k] = 0
    global _local_cache
    _local_cache = (0.0, set())
