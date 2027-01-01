"""稼働中のローカル LLM の利用状況のスナップショット（`/models/llama/capacity` とホームの要約が共有する）。

ホームが数秒ごとに読むので、`llama.list_instances()`（モデルごとに systemctl を起動する）は 1 回だけ、
イベントループの外（スレッド）で取り、残りはそれを使い回す。以前は 1 回の呼び出しで 4 回、うち 3 回はループを止めていた
（#817）。同じ機能の道を 2 本にしないため、要約（`app/home/summary.py`）もここを呼ぶ。
"""
from __future__ import annotations

import asyncio

from app.platforms import host


async def snapshot() -> dict:
    """稼働中エンドポイントの利用状況をまとめて返す（ダッシュボード表示用）。

    LLM並列（使用中/最大）・待ち行列・KV使用量を1回で取れるようにする。
    OMo 導入時は設定済みの論理並列も添えて、負荷の見当を付けられるようにする。
    """
    from app.models_mgmt import llama

    # 表示対象はチャット用モデル（role=llm）だけ。embedding / reranker は
    # RAG の補助で並列駆動の対象ではなく、並べると本来見たい行が埋もれる。
    # llama.list_instances() はモデルごとに systemctl を起動する。ホームが数秒ごとに呼ぶので、
    # 1 回だけ、イベントループの外（スレッド）で取り、残りはそれを使い回す（以前は 1 回の呼び出しで 4 回、うち 3 回はループを止めていた）。
    instances = await asyncio.to_thread(llama.list_instances)
    chat_aliases = {
        str(i["alias"]) for i in instances
        if str(i.get("role", "llm")) == "llm"
    }
    running = [
        e for e in llama.list_endpoints(instances)
        if e.get("running_alias") and str(e["running_alias"]) in chat_aliases
    ]
    capacities = await asyncio.gather(*(
        llama.endpoint_capacity(int(e["port"])) for e in running
    )) if running else []

    # 起動に失敗しているモデルは「読み込み待ち」と紛らわしいので、理由を添えて別に返す。
    failed = [
        {"alias": str(i["alias"]), "port": int(i.get("port") or 0),
         "error": str(i.get("last_error") or "")}
        for i in instances
        if str(i.get("role", "llm")) == "llm" and i.get("runtime_status") == "FAILED"
    ]

    endpoints = [
        {"id": e["id"], "label": e["label"], "port": e["port"],
         "running_alias": e["running_alias"], **capacity}
        for e, capacity in zip(running, capacities, strict=True)
    ]
    # Strata / Maya-S / Radiance report no llama.cpp-style /metrics: ControlDeck times the
    # requests it relays to them (live_stats). Same shape, so the widget shows them alike.
    from app.models_mgmt import live_stats, local_llm
    from app.monitoring.electricity import accumulator
    others = [item for item in await asyncio.to_thread(local_llm.llm_instances, without_llama=True)
              if item.get("runtime") != "llama.cpp" and item.get("loaded")]
    contexts = await asyncio.gather(*(_engine_context(item) for item in others)) if others else []
    for item, (ctx_active, ctx_max, own) in zip(others, contexts, strict=True):
        port = int(item.get("port") or 0)
        stats = live_stats.snapshot(port)
        # エンジンが自分で測った速さがあればそれを使う（Strata / Maya-S）。無い分は ControlDeck の中継の計測。
        busy_now = min(max(1, int(item.get("n_parallel") or 1)), stats["busy"])
        if own["live"] > 0 and busy_now > 0:
            # 非ストリームでも、エンジンが生成中なら最初の応答まで prefill 扱いにしない。
            if stats["phase"] == "prefill":
                stats["phase"] = "generate"
                stats["prefilling"] = min(stats["prefilling"], busy_now - 1)
            stats["tokens_per_second"] = own["live"] * max(1, busy_now - stats["prefilling"])
            stats["tokens_per_second_single"] = own["live"]
        elif own["decode"] > 0 and busy_now == 0:
            stats["tokens_per_second"], stats["tokens_per_second_single"] = 0.0, own["decode"]
        if own["prefill"] > 0:
            stats["prefill_tokens_per_second"] = own["prefill"]
        slots = max(1, int(item.get("n_parallel") or 1))
        ctx = ctx_max or int(item.get("ctx_size") or 0)
        endpoints.append({
            "id": f"{item['runtime']}:{item['alias']}", "label": str(item["alias"]), "port": port,
            "running_alias": str(item["alias"]), "runtime": str(item["runtime"]),
            "available": True, "slots": slots, "busy": min(slots, stats["busy"]),
            "ctx_total": ctx, "ctx_used": 0, "ctx_free": ctx, "usable": ctx,
            "deferred": max(0, stats["busy"] - slots), "accepting": stats["busy"] < slots,
            "tokens_per_second": stats["tokens_per_second"],
            "tokens_per_second_single": stats["tokens_per_second_single"],
            "phase": stats["phase"], "prefill_tokens_per_second": stats["prefill_tokens_per_second"],
            "prefilling": stats["prefilling"], "prompt_tokens": stats["prefill_total_tokens"],
            "prompt_tokens_done": stats["prefill_done_tokens"],
            "timed_by_controldeck": True,
            # 実行中（無ければ直前）の 1 本の「プロンプト + 生成」。KV の使用量ではない。
            "ctx_active": ctx_active,
        })
    # 動いているモデルが無いとき、Home に出す「最後に見えていたローカル LLM」（アンロード中の表示）。
    from app.models_mgmt import llm_last_seen
    last_local = await asyncio.to_thread(llm_last_seen.update, endpoints)
    # LLM が処理していた間の PC 全体の電力と電気代（Home の LLM カード）。
    # 登録した推論ノード（別の機械）の空き枠。同じ形 {node_id・trust・kind・models・slots_total・slots_busy・latency_ms・healthy}。
    # 登録が無ければ空（今までの 1 台の応答は変わらない）。この機械の行は今の endpoints から作る。
    from app.models_mgmt import nodes

    remote = await asyncio.to_thread(nodes.capacity_remote)
    node_rows: list[dict] = []
    if remote:
        node_rows = [nodes.local_capacity_row({
            "models": [str(e["running_alias"]) for e in endpoints],
            "slots_total": sum(int(e.get("slots") or 1) for e in endpoints) or 1,
            "slots_busy": sum(int(e.get("busy") or 0) for e in endpoints)}), *remote]
    return {"endpoints": endpoints, "failed": failed, "power": accumulator.llm_snapshot(),
            "last_local": last_local, "nodes": node_rows}


async def _engine_context(item: dict) -> tuple[int | None, int | None, dict]:
    """(コンテキストに入っているトークン数, 最大, エンジン自身の速さ)。Strata と Maya-S は自分の /metrics を読み、
    それ以外（Radiance）は ControlDeck が中継した直前の 1 本から数える。"""
    import httpx
    from app.http_tls import shared_ssl_context

    from app.models_mgmt import live_stats

    port = int(item.get("port") or 0)
    if item.get("runtime") in ("strata", "maya-s") and port:
        try:
            async with httpx.AsyncClient(verify=shared_ssl_context(), trust_env=False, timeout=1.5) as client:
                response = await client.get(f"http://127.0.0.1:{port}/metrics")
            if response.status_code == 200:
                data = response.json()
                engine = data.get("engine") if isinstance(data, dict) and isinstance(data.get("engine"), dict) else {}
                limit = engine.get("max_context")
                return (live_stats.context_from_metrics(data),
                        int(limit) if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0 else None,
                        live_stats.speeds_from_metrics(data))
        except (httpx.HTTPError, ValueError):
            pass
    if item.get("runtime") == "splash":
        from app.models_mgmt import splash

        limit = (await splash.engine_status(str(item["alias"]))).get("context")
        return live_stats.last_context(port), limit or None, live_stats.speeds_from_metrics(None)
    return live_stats.last_context(port), None, live_stats.speeds_from_metrics(None)


# ---------------------------------------------------------------- ノードごとの空き枠（スウォーム・複数の機械の構成が使う）

LOCAL_NODE_ID = "local"


def node_slots(extra: list[dict] | None = None) -> list[dict]:
    """機械（ノード）ごとの枠。今はこの推論 PC 1 台（node_id="local"・trust="local"）だけ。

    形: {node_id, trust（local / home_lan / external）, kind（linux / mac）, models（名前の一覧）, slots_total, slots_busy,
    latency_ms, healthy}。Mac・ゲーム用 PC を足すときは extra に同じ形の辞書を渡す（`slots_total` が入っていればそのまま使う）。
    枠の数えかたは parallel_slots（slots_of・伸びないランタイムは 1）と、同じ中継の使用中の数（swap_scheduler）を使い回す。
    スウォーム（commander/team_swarm.py）はここから空きを読む。同期の関数（イベントループを止める重い読みはしない）。
    """
    from app.models_mgmt import local_llm, parallel_slots

    total = 0
    busy = 0
    models: list[str] = []
    try:
        items = [i for i in local_llm.llm_instances() if i.get("loaded") or i.get("runtime_status") in ("RUNNING", "ACTIVE")]
    except Exception:  # noqa: BLE001 - 設定が読めなくても枠は 1 として返す
        items = []
    try:
        from app.models_mgmt import swap_scheduler

        running = swap_scheduler.get_scheduler()._running  # noqa: SLF001
    except Exception:  # noqa: BLE001
        running = {}
    for item in items:
        alias = str(item.get("alias") or "")
        models.append(alias)
        total = max(total, parallel_slots.slots_of(item))
        busy += int(running.get(alias, 0) or 0)
    local = {"node_id": LOCAL_NODE_ID, "trust": "local", "kind": host.node_kind, "models": models,
             "slots_total": max(1, total), "slots_busy": min(busy, max(1, total)), "latency_ms": 0, "healthy": True}
    return [local, *[_clean_node(n) for n in extra or []]]


def _clean_node(node: dict) -> dict:
    return {"node_id": str(node.get("node_id") or ""), "trust": node.get("trust") if node.get("trust") in ("local", "home_lan", "external") else "external",
            "kind": node.get("kind") if node.get("kind") in ("linux", "mac") else "linux", "models": [str(m) for m in node.get("models") or []],
            "slots_total": max(0, int(node.get("slots_total") or 0)), "slots_busy": max(0, int(node.get("slots_busy") or 0)),
            "latency_ms": node.get("latency_ms"), "healthy": node.get("healthy") is not False,
            "provider": str(node.get("provider") or "")}


def free_by_node(extra: list[dict] | None = None, *, in_use: dict[str, int] | None = None) -> list[dict]:
    """node_slots に空き（free）を足す。in_use はスウォームの仕事がノードごとに使っている数（中継の数と大きい方を使う）。"""
    out = []
    for node in node_slots(extra):
        used = max(int(node["slots_busy"]), int((in_use or {}).get(node["node_id"], 0)))
        out.append({**node, "slots_busy": min(used, node["slots_total"]),
                    "free": max(0, node["slots_total"] - used) if node["healthy"] else 0})
    return out
