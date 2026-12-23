"""ノード（別の機械の代理）のモデルの取得と保存（ControlDeckNode 0.7.0 の /control/cache/*。約束は CONTRACT.md 2.3 節）。

2026-12-20 利用者「推論 PC の LLM フォルダを共有し、自由に読み取りのみできるようにして」。推論 PC の model-share（app/model_share。
読み取りだけ・LAN と Tailscale だけ）から、ノードが必要なモデルを自分で取り、容量の上限の中で保存する。手作業の写しをなくす。

ここがやること:
- ノードから見た model-share の住所を決めて、ペアのあと・設定の保存のときに送る（ノードは住所を ControlDeck から受け取る）。
- 設定・一覧・取得・取り消し・固定・消去の中継（ペア済み・主の司令塔の鍵だけ。node_ops.call と同じ道）。
- node_router が「使いたいモデルをどのノードも持っていない」とき、利用者がそのノードで「必要なら取る」（auto_fetch）を許していれば、
  取得を頼んで 503 + Retry-After で「取得中」と知らせる（既定は取らない = 今の動き）。
守る: model-share が出すのはモデルの重みだけ（知識・守る資料は出さない。model_share.policy の除外のまま）。住所の変更・取得の依頼は監査に残す。
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import time
from typing import Any
from urllib.parse import urlsplit

from app.models_mgmt import node_ops, nodes

logger = logging.getLogger("control_deck.models.node_cache")
_audit_log = logging.getLogger("control_deck.audit")

ACTIONS = ("settings", "fetch", "cancel", "pin", "remove")
UNITS_TTL_S = 120.0
_units_cache: dict[str, tuple[float, list[dict]]] = {}


def _node_host(node: dict) -> str:
    return urlsplit(str(node.get("base_url") or "")).hostname or ""


def local_address_towards(host: str) -> str:
    """そのノードへ出ていくときに使う、この機械の住所（UDP の connect は何も送らない。Tailscale のノードなら Tailscale の住所になる）。"""
    if not host:
        return ""
    try:
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        with socket.socket(family, socket.SOCK_DGRAM) as s:
            s.connect((host, 9))
            return s.getsockname()[0]
    except OSError:
        return ""


def share_url_for(node: dict) -> tuple[str, list[str]]:
    """ノードから見た model-share の住所と、問題の一覧（空なら問題なし）。共有が止まっている・ノードの住所が許可の外なら問題として返す。"""
    from app.model_share import settings as share_settings
    from app.model_share.server import _nets, peer_allowed

    cfg = share_settings.load()
    problems: list[str] = []
    host = _node_host(node)
    mine = local_address_towards(host)
    if not mine:
        return "", ["この機械からノードへの経路が見つかりません"]
    try:
        if ipaddress.ip_address(mine).is_loopback:
            return "", ["ノードがこの機械と同じ（loopback）です。共有の住所を決められません"]
    except ValueError:
        pass
    if not cfg.enabled:
        problems.append("モデルの共有（設定 › AI › モデルの共有）が止まっています")
    try:
        if not peer_allowed(host, _nets(cfg)):
            problems.append(f"ノード {host} は共有の接続元の許可（allowed_peers）に入っていません")
    except ValueError:
        pass
    h = f"[{mine}]" if ":" in mine else mine
    return f"http://{h}:{cfg.port}", problems


async def call(node: dict, method: str, path: str, body: Any = None, timeout: float = 30.0) -> dict:
    return node_ops._check(*await node_ops.call(node, method, path, json_body=body, timeout=timeout), ok=(200, 202))  # noqa: SLF001


async def state(node: dict) -> dict:
    return await call(node, "GET", "/control/cache")


async def remote(node: dict) -> dict:
    return await call(node, "GET", "/control/cache/remote", timeout=45.0)


async def act(node: dict, action: str, args: dict | None = None) -> dict:
    if action not in ACTIONS:
        raise node_ops.OpsError(400, f"action は {'・'.join(ACTIONS)} のどれかです", "bad_action")
    return await call(node, "POST", f"/control/cache/{action}", dict(args or {}))


async def push_share_url(node: dict) -> dict:
    """ノードへ共有の住所を送る（ペアのあと・設定の保存のとき・「住所を送り直す」）。失敗しても例外にせず結果を返す。"""
    try:
        url, problems = await asyncio.to_thread(share_url_for, node)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "share_url": "", "problems": [f"住所を決められません: {exc.__class__.__name__}"]}
    if not url:
        return {"ok": False, "share_url": "", "problems": problems}
    try:
        res = await act(node, "settings", {"share_url": url})
    except node_ops.OpsError as exc:
        return {"ok": False, "share_url": url, "problems": problems + [exc.message]}
    _audit_log.warning("audit action=inference_node.share_url node=%s result=ok", node["id"])
    return {"ok": True, "share_url": url, "problems": problems, "settings": res.get("settings")}


def eligible_nodes() -> list[dict]:
    """取得を頼めるノード: 利用者が「必要なら取る」を許し、ペア済みで主の司令塔の鍵があり、使える状態のもの。"""
    out = []
    for n in nodes.list_nodes():
        if not n.get("auto_fetch") or not n.get("enabled", True) or n.get("provider"):
            continue
        if not node_ops.paired(n)[0] or not nodes.can_manage(n):
            continue
        out.append(n)
    return out


async def _units(node: dict) -> list[dict]:
    hit = _units_cache.get(node["id"])
    if hit and time.monotonic() - hit[0] < UNITS_TTL_S:
        return hit[1]
    res = await remote(node)
    units = [u for u in res.get("units") or [] if isinstance(u, dict)]
    _units_cache[node["id"]] = (time.monotonic(), units)
    return units


def _progress_text(job: dict, queued: int) -> str:
    done, total = job.get("bytes_done") or 0, job.get("bytes_total") or 0
    pct = f"{int(100 * done / total)}%" if total else "準備中"
    state = job.get("state")
    if state == "paused":
        return f"一時停止（{job.get('paused_reason') or '待機'}）"
    return f"{pct}（順番待ち {queued} 件）" if queued > 1 else pct


async def ensure(model: str) -> dict | None:
    """使いたいモデルをどのノードも持っていないとき、取得を頼める（auto_fetch のノードの共有に在る）なら頼み、状況を返す。
    該当なし（許したノードが無い・共有に無い）は None（呼び出し側は今までの 503 を返す）。"""
    cands = eligible_nodes()
    if not cands or not model:
        return None
    for node in cands:
        try:
            units = await _units(node)
            unit = next((u for u in units if u.get("kind") == "gguf" and u.get("label") == model), None)
            if unit is None:
                continue
            st = await state(node)
        except node_ops.OpsError as exc:
            logger.info("node_cache.ensure: node=%s: %s", node["id"], exc.message)
            continue
        job = st.get("job") or {}
        queued = [q for q in st.get("queue") or [] if q.get("paths") == unit.get("paths")]
        running = bool(queued) or (job.get("state") == "running" and model in str(job.get("target") or ""))
        if not running:
            if any(i.get("id") and model in str(i.get("name") or "") for i in st.get("items") or []):
                return {"node": node["id"], "state": "saved", "message": f"モデル {model} は {node['name']} に保存済みです。読み込み・反映を待っています"}
            try:
                await act(node, "fetch", {"root": unit["root"], "paths": unit["paths"], "load": model})
            except node_ops.OpsError as exc:
                logger.warning("node_cache.ensure: 取得を頼めません node=%s: %s", node["id"], exc.message)
                continue
            _audit_log.warning("audit action=inference_node.cache_fetch node=%s model=%s result=requested", node["id"], model[:120])
            return {"node": node["id"], "state": "requested", "message": f"モデル {model} を {node['name']} へ取得し始めました（推論 PC の共有から）"}
        return {"node": node["id"], "state": "fetching",
                "message": f"モデル {model} を {node['name']} へ取得中です {_progress_text(job, len(st.get('queue') or []))}"}
    return None


def reset() -> None:
    _units_cache.clear()
