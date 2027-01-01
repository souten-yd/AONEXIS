"""会話の始まりの「いま何を待っているか」を画面の段へ直す。

会話の最初の 1 トークンが出るまでの間に、モデルは (1) 起動・載せ替え中、(2) 他のモデルの起動や
実行中の要求の終わり待ち、(3) 載っていてプロンプトを読んでいる（プリフィル）のどれかにいる。
以前は最初から「プリフィル中」と出していたので、モデルのロード中でもプリフィルに見えた
（2026-11-29 利用者「モデルをロードしていなくて会話を始めると『プリフィル中』と出る」）。

返す段は画面の文言と対応する: loading=モデルを起動中 / queued=順番待ち / prefill=読み込み中（プリフィル）/
waiting=応答待ち（外のモデルなど、こちらでは段が見えない）。
"""
from __future__ import annotations

import asyncio

WAIT_POLL_SECONDS = 1.0
WAITING = {"phase": "waiting", "detail": "モデルの応答を待っています"}


def classify(wait: dict | None, *, local: bool, loaded: bool | None, starting: bool = False) -> dict:
    """段の判定（副作用なし）。wait は SwapScheduler.wait_state、loaded は載っているか（不明は None）。"""
    if not local:
        return dict(WAITING)
    if wait:
        kind = wait.get("kind")
        names = "・".join(wait.get("waiting_for") or [])
        if kind == "loading":
            return {"phase": "loading", "detail": "モデルを起動中（載せ替え）"}
        if kind == "queued_start":
            return {"phase": "queued", "detail": f"順番待ち（{names} の起動の終わりを待っています）"}
        if kind == "queued_swap":
            return {"phase": "queued", "detail": f"順番待ち（{names} の載せ替えの終わりを待っています）"}
        return {"phase": "queued", "detail": "順番待ち（実行中の生成の終わりを待っています）"}
    if loaded is False:
        return {"phase": "loading", "detail": "モデルを起動中" if starting else "モデルを読み込んでいます"}
    return {"phase": "prefill", "detail": "読み込み中（プリフィル）"}


def _loaded_state(alias: str) -> tuple[bool | None, bool]:
    from app.models_mgmt import swap_scheduler

    info = swap_scheduler.default_snapshot().models.get(alias)
    if info is None or info.role != "llm":
        return None, False
    return info.loaded, info.starting


def _spread(model: str, messages: list[dict]) -> dict | None:
    """「自動」で空いている手元の機械へ分けた依頼の段。この機械で動くなら None。"""
    from app.models_mgmt import auto_spread, nodes, usage_placement

    if model not in ("", "auto"):
        return None
    chosen = auto_spread._was(auto_spread._thread({"messages": messages}))  # noqa: SLF001 - 決めた行き先を読むだけ
    if chosen in ("", nodes.LOCAL_ID):
        return dict(WAITING) if auto_spread.crowded(model, usage_placement.current_usage()) else None      # これから決まる
    node = nodes.get(chosen)
    if node is None or not nodes.is_available(node):
        return None
    return _there(node)


def _there(node: dict) -> dict:
    """読み込み済みの別の機械で待っている依頼の段。枠が埋まっていると、順番待ちか読み込み中かはこちらから見えない。"""
    from app.models_mgmt import nodes

    machine = node.get("name") or node["id"]
    if nodes.state(node["id"]).inflight > nodes.slots_total(node):
        return {"phase": "queued", "detail": f"{machine} の順番待ち（ほかの生成の終わりを待っています）"}
    if nodes.slots_busy(node) >= nodes.slots_total(node):
        return {"phase": "waiting", "detail": f"{machine} の応答を待っています"}
    return {"phase": "prefill", "detail": f"{machine} で読み込み中（プリフィル）"}


def _on_machine(model: str, messages: list[dict]) -> dict | None:
    """別の機械で動く依頼の段（機械を起こしている・モデルを読み込んでいる・順番待ち・読み込み中）。この機械で動くなら None。"""
    from app.models_mgmt import node_router, node_wake, nodes

    found = node_router.destination(model)
    if found is None:
        return _spread(model, messages)
    node, name = found
    machine = node.get("name") or node["id"]
    if node_wake.is_waking(node["id"]) or not nodes.is_available(node):
        from app.models_mgmt import usage_placement

        if node_router.standing(model) is not None:
            return None                 # だれも起こしていない（または「今すぐ答える」を押した）: この機械が代わりに答える。この機械の段を出す

        # waking = 待たずにこの機械で答えられる依頼のときだけ、その機械の id（画面が「この機械で今すぐ答える」を出す）
        here = node_wake.is_waking(node["id"]) and node_router._away(model) is not None and node_router.stands_in(usage_placement.current_usage())  # noqa: SLF001
        return {"phase": "loading", "detail": f"{machine} を起こしています（{node_wake.seconds_text(node)}）", **({"waking": node["id"]} if here else {})}
    if not nodes.has_loaded(node, name):
        return {"phase": "loading", "detail": f"{machine} でモデルを読み込んでいます"}
    return _there(node)


def _alias_at(base_url: str) -> str:
    """ゲートウェイを通さず、この機械のモデルへ直に送る会話の、モデルの登録名。こちらのモデルでなければ空。"""
    from urllib.parse import urlsplit

    from app.models_mgmt import nodes, swap_scheduler

    where = urlsplit(str(base_url or ""))
    if not where.port or not nodes._is_loopback(where.hostname or ""):  # noqa: SLF001
        return ""
    return next((name for name, info in swap_scheduler.default_snapshot().models.items() if info.port == where.port), "")


def _short_of_room(room: dict) -> dict:
    """メモリー（VRAM）が空くのを待っている段。空かなければ、起動せずに理由を返す（vram_gate）。
    空きは 1 GiB きざみ（細かく揺れるたびに行が変わると、画面の秒数が数え直しになる）。"""
    free, need = (int(room.get(key) or 0) / 2 ** 30 for key in ("free_bytes", "need_bytes"))
    return {"phase": "queued", "detail": f"{room['message']}（空き 約 {free:.0f} GiB・必要 {need:.1f} GiB）"}


async def current(base_url: str, model: str, messages: list[dict] | None = None) -> dict:
    """いまの段。messages は送る発言（「自動」の依頼がどの機械へ行ったかを知るため）。調べられなければ、実態の分からない「応答待ち」ではなく安全側の prefill にはしない。"""
    from app.models_mgmt import gateway, swap_scheduler, vram_gate

    if str(model or "").startswith("cloud:"):
        return classify(None, local=False, loaded=None)
    try:
        if not gateway.is_gateway_url(base_url):
            from app.security.offline import is_local_endpoint
            alias = await asyncio.to_thread(_alias_at, base_url)
            if not alias:
                return classify(None, local=bool(is_local_endpoint(base_url, model)), loaded=None)
        elif remote := await asyncio.to_thread(_on_machine, model, messages or []):
            return remote
        else:
            from app.models_mgmt import node_router

            stand = await asyncio.to_thread(node_router.standing, model)
            alias = str((stand or await asyncio.to_thread(gateway.resolve_instance, model))["alias"])
            if stand is not None and not stand.get("loaded") and not vram_gate.status(alias).get("vram_wait"):
                return {"phase": "loading", "detail": "この機械でモデルを読み込んでいます"}
        if room := vram_gate.status(alias).get("vram_wait"):
            return _short_of_room(room)
        loaded, starting = await asyncio.to_thread(_loaded_state, alias)
        wait = swap_scheduler.get_scheduler().wait_state(alias)
    except Exception:  # noqa: BLE001 - 表示のための調べものが会話を止めない
        return dict(WAITING)
    return classify(wait, local=True, loaded=loaded, starting=starting)
