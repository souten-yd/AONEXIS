"""LLM の「新しい世代」の印（Models の目録の行に出す。取得・入れ替えは自動ではしない）。

2026-12-19 利用者「同じリポジトリで自動更新を入れ、LLM についても適用して」。LLM は 1 つが数十〜百 GB あり、ディスクも
少ないので、**自動の取得・入れ替えはしない**。1 日 1 回、目録（runtime_catalog）の HF のリポジトリごとに新しい世代
（models_mgmt/successors）と、白名単の作り手の無検閲版を探し、印と導線だけを出す（取得は既存の登録の画面から利用者が行う）。
そのランタイムが読めない形式は「このランタイムでは使えません」と分かる形にする
（Strata は GSQ-RCO・Unsloth UD-*・Q8_0 だけ。Radiance は .rad、llama.cpp は GGUF、Maya は Maya の量子化）。
形式の判定は名前だけ（追加の問い合わせをしない）。"""
from __future__ import annotations

import logging
import re
import time

from app.config import data_dir
from app.features.auto_update import _read, _write
from app.models_mgmt import successors, uncensored_whitelist

logger = logging.getLogger("control_deck.models.successor_scan")

CHECK_MAX_AGE = 24 * 3600.0
# 公式の作り手・量子化の作り手（元の作者と同じ前置きの名前の物だけが候補になる）
TRUSTED_MAKERS = ("unsloth", "bartowski", "lmstudio-community", "ggml-org", "ISTA-DASLab", "Qwen", "StillDeadcode",
                  "peasantsmith", "slybase")
_RUNTIME_OWNERS = {"radiance": ("stilldeadcode",), "sly-radiance": ("slybase",), "maya": ("peasantsmith",)}


def _path():
    return data_dir() / "updates" / "llm-successors.json"


def usable_in(runtime: str, repo: str) -> tuple[bool, str]:
    """そのランタイムが読める形式か（名前だけで判定）。読めないときは理由を返す。"""
    owner, _, name = repo.partition("/")
    low = name.lower()
    if runtime == "strata":
        if owner.lower() == "unsloth" or "gsq-rco" in low or "q8_0" in low:
            return True, "Strata が読める形式です"
        return False, "このランタイムでは使えません（Strata は GSQ-RCO・Unsloth UD-*・Q8_0 だけ）"
    if runtime == "llama":
        return ("gguf" in low, "GGUF です" if "gguf" in low else "このランタイムでは使えません（llama.cpp は GGUF だけ）")
    if runtime == "mlx":
        ok = "mlx" in low
        return ok, "MLX 形式です" if ok else "このランタイムでは使えません（MLX は MLX 形式だけ）"
    if runtime in _RUNTIME_OWNERS:
        ok = owner.lower() in _RUNTIME_OWNERS[runtime]
        return ok, "このランタイムの公式の置き場です" if ok else "このランタイムでは使えません（公式の置き場の形式だけ）"
    return False, "このランタイムでは使えません"


def _owners(repo: str, uncensored: bool) -> list[str]:
    whitelist = [row["url"].rstrip("/").rsplit("/", 1)[-1] for row in uncensored_whitelist.table()]
    return list(dict.fromkeys([repo.split("/", 1)[0], *TRUSTED_MAKERS, *whitelist]))


def _targets() -> dict[tuple[str, str], bool]:
    """(runtime, repo) → 無検閲か。目録（登録の画面と同じ表）の HF のリポジトリ。"""
    from app.models_mgmt import runtime_catalog

    out: dict[tuple[str, str], bool] = {}
    for spec in runtime_catalog.host_runtimes():
        try:
            entries = runtime_catalog.entries_for(spec["id"])
        except Exception as exc:  # noqa: BLE001 - 1 つのランタイムの失敗で他を止めない
            logger.info("目録を読めませんでした %s: %s", spec["id"], exc)
            continue
        for entry in entries:
            if entry.repo and re.fullmatch(r"[^/\s]+/[^/\s]+", entry.repo) and successors.parse_name(entry.repo):
                out.setdefault((spec["id"], entry.repo), entry.uncensored)
    return out


def scan_all(force: bool = False) -> dict:
    """目録の全リポジトリを確かめて保存する（読むだけ。時間がかかるので thread で呼ぶ）。"""
    items: dict[str, dict] = {}
    for (runtime, repo), uncensored in _targets().items():
        try:
            found = successors.scan(repo, _owners(repo, uncensored), format_check=lambda cand, rt=runtime: usable_in(rt, cand), force=force)
        except RuntimeError as exc:
            items[f"{runtime}|{repo}"] = {"candidates": [], "error": str(exc)[:200]}
            continue
        items[f"{runtime}|{repo}"] = {"candidates": [c.row() for c in found[:3]], "error": ""}
    saved = {"checked_at": time.time(), "items": items}
    _write(_path(), saved)
    return saved


def view() -> dict:
    """GET /models/successors の本体。候補があるリポジトリだけ（画面の印）。"""
    saved = _read(_path())
    items = saved.get("items") if isinstance(saved.get("items"), dict) else {}
    return {"checked_at": float(saved.get("checked_at") or 0),
            "items": {key: row for key, row in items.items() if row.get("candidates")}}


async def refresh_if_stale() -> bool:
    import asyncio

    if time.time() - float(_read(_path()).get("checked_at") or 0) < CHECK_MAX_AGE:
        return False
    await asyncio.to_thread(scan_all)
    return True
