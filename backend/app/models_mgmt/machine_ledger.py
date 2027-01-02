"""機器の状態の台帳（ゲートウェイが振り分けの判断に使う情報を、機器ごとに 1 つの形で集める。2026-12-21 利用者）。

新しい問い合わせは足さない: 既存の健康確認（nodes.probe_all・30 秒ごと）と要求の結果が nodes の状態に入れた値を、1 つの形に読み替えるだけ。
この PC も同じ形で載せる（取れる項目だけ。GPU・ゲームの状態は無い）。登録したノード（Linux のゲーム PC・Mac mini など）は種類を問わず同じ形。
各項目の「いつの値か」は `last_checked`（epoch 秒）と `age_s`。古すぎる値（STALE_S 以上）は fresh=False にし、条件の判定は安全側（使わない）に倒す。
形（entry）: id・name・kind・hand・reachable（True/False/None=不明）・status・busy_reason・game（ゲーム・配信などで外されている）・slots_total・slots_busy・
  models・loaded・gpu・vram・ema_ms・p95_ms・last_error・last_checked・age_s・fresh
足りない項目（Mac の代理が返すべきもの。今の口に無い）: ゲーム・配信の種類（SteamShine の activity。いまは busy の理由だけ）・待ちの数・
  モデルごとの文脈の上限（model_info にあれば）・GPU の温度・直近の 429/400/時間切れの内訳（いまは最後のエラー文だけ）。
"""
from __future__ import annotations

import time

from app.models_mgmt import nodes

STALE_S = 60.0


def _entry_remote(node: dict) -> dict:
    view = nodes.view(node)
    checked = float(view.get("last_checked") or 0.0)
    age = (time.time() - checked) if checked else None
    status = view["status"]
    return {
        "id": node["id"], "name": view["name"], "kind": view["kind"], "hand": nodes.is_hand(node),
        "reachable": None if status in ("unknown", "warming", "waking") else status in ("up", "busy"),
        "status": status, **nodes.mood(view), "busy_reason": view.get("busy_reason") or "", "game": bool(view.get("busy_reason")) and status == "busy",
        "slots_total": view["slots_total"], "slots_busy": view["slots_busy"], "models": view["models"], "loaded": view.get("loaded"),
        "gpu": view.get("gpu"), "vram": view.get("vram"), "ema_ms": view.get("latency_ms"), "p95_ms": view.get("p95_ms"),
        "last_error": view.get("last_error") or "", "last_checked": checked, "age_s": None if age is None else round(age, 1),
        "fresh": age is not None and age < STALE_S,
    }


def entry(node_id: str) -> dict | None:
    node = nodes.get(node_id)
    return _entry_remote(node) if node is not None else None


def local_entry() -> dict:
    view = nodes.local_view()
    return {"id": nodes.LOCAL_ID, "name": view["name"], "kind": view["kind"], "hand": True, "reachable": True, "status": "up", "busy_reason": "", "game": False,
            "slots_total": view["slots_total"], "slots_busy": view["slots_busy"], "models": view["models"], "loaded": None, "gpu": None, "vram": None,
            "ema_ms": None, "p95_ms": None, "last_error": "", "last_checked": time.time(), "age_s": 0.0, "fresh": True}


def newer(probe: dict, card: dict | None) -> dict:
    """直接の問い合わせ（probe）の値と、板の状態カードの値のうち、新しい方を採る（掲示板の読み取り欄。段 1 は採り方だけ。書き出しは段 2）。
    card は同じ形の一部（status・busy_reason・game・slots_*・last_checked）。古い方の値は捨てる。出どころは `source`（probe / board）。"""
    base = {**probe, "source": probe.get("source", "probe")}
    if not card or float(card.get("last_checked") or 0) <= float(base.get("last_checked") or 0):
        return base
    merged = {**base, **{k: v for k, v in card.items() if k in _CARD_KEYS}}
    merged["age_s"] = round(max(0.0, time.time() - float(merged["last_checked"])), 1)
    merged["fresh"] = merged["age_s"] < STALE_S
    merged["source"] = "board"
    return merged


_CARD_KEYS = ("status", "busy_reason", "game", "reachable", "slots_total", "slots_busy", "last_checked", "models", "loaded")


def snapshot() -> list[dict]:
    """この PC と登録した全ノードの台帳。"""
    return [local_entry(), *(_entry_remote(n) for n in nodes.list_nodes())]


# 条件の表（あとから足すときはここへ 1 行）: id → (画面の名前, 判定(entry) → (通す?, 飛ばす理由))
def _no_game(e: dict) -> tuple[bool, str]:
    return (not e["game"], f"ゲーム・配信中（{e['busy_reason'] or 'busy'}）のため")


def _free_slot(e: dict) -> tuple[bool, str]:
    return (e["slots_busy"] < e["slots_total"], f"枠が埋まっている（{e['slots_busy']}/{e['slots_total']}）ため")


CONDITIONS: dict[str, tuple[str, object]] = {
    "no_game": ("ゲーム・配信をしていないとき", _no_game),
    "free_slot": ("枠に空きがあるとき", _free_slot),
}


def check(condition: str, e: dict) -> tuple[bool, str]:
    """条件を台帳の値で判定する。値が古い・条件が未知のときは通さない（安全側）。"""
    spec = CONDITIONS.get(condition)
    if spec is None:
        return False, f"条件 {condition} を知らないため"
    if not e["fresh"]:
        return False, "台帳の値が古い（60 秒以上）ため"
    return spec[1](e)
