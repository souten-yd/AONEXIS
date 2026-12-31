"""「このモデルはこの機械のメモリに載るか」の判断を 1 か所で持つ（目録の画面と GPU の受け入れの両方が読む）。

2026-12-19 利用者「目録のモデルを最新化して」「メモリに乗るかの判断も正確にして」。
同じ日、GPU の受け入れが Qwen4 を断り続けた（見積り 31.8GiB が GPU の総量 31.9GiB とほぼ同じで、
CPU だけの埋め込みモデル 1.08GiB の「予約」が入るだけで届かなかった）。画面の判断と受け入れの見積りが
別々の決め打ちを持っていたのが根にあるので、元の順を 1 つにそろえる。

元の順（上のものがあれば下は使わない）:
  1. runtime  ランタイム自身の判定。Strata は本体の目録の行（verdict・need_vram_gb・need_ram_gb）、
              Maya は probe の必要メモリ（memory_gb）と blockers。
  2. measured 載せたときの GPU の使用量の実測（data/llm-gpu-measured.json。載っている間に観測した値の中央値）。
  3. estimate 目録の目安（重みの大きさ・GGUF のファイルの大きさ・LARGE_RUNTIME_BYTES などの決め打ち）。
  4. unknown  どれも無い。「載らない」とは言わない。

RAM と VRAM は分けて数える。RAM は /proc/meminfo（MemTotal・MemAvailable）、VRAM は GPU の総量。
"""
from __future__ import annotations

import json
import logging
import os
import statistics
import threading
import time
from collections import deque
from pathlib import Path

from app.config import data_dir
from app.platforms import host

logger = logging.getLogger("control_deck.models.model_fit")

GIB = 1024 ** 3
GB = 1000 ** 3

BASIS_RUNTIME = "runtime"
BASIS_MEASURED = "measured"
BASIS_ESTIMATE = "estimate"
BASIS_UNKNOWN = "unknown"
BASIS_LABELS = {
    BASIS_RUNTIME: "ランタイムの判定",
    BASIS_MEASURED: "実測",
    BASIS_ESTIMATE: "目安",
    BASIS_UNKNOWN: "不明",
}


# ---------------------------------------------------------------- この機械

def meminfo() -> dict:
    """RAM の総量と空き（バイト）。読めなければ 0。"""
    mem = host.memory()
    return {"total": mem.total, "available": mem.available} if mem else {"total": 0, "available": 0}


def machine() -> dict:
    """この機械の RAM と最大の GPU の VRAM（バイト）。"""
    from app.models_mgmt import strata_memory

    mem = meminfo()
    gpu = {}
    try:
        gpu = strata_memory.hardware().get("gpu") or {}
    except Exception:  # noqa: BLE001 - GPU が読めなくても RAM の判断は出す
        gpu = {}
    return {
        "ram_total": mem["total"], "ram_available": mem["available"],
        "vram_total": int(gpu.get("total") or host.gpu_memory_limit() or 0), "vram_available": int(gpu.get("available") or 0),
    }


# ---------------------------------------------------------------- 実測（載っている間の GPU の使用量）

_SAMPLE_EVERY_S = 60.0       # 同じモデルの標本はこの間隔より詰めない（載せた直後の値の偏りを避ける）
_SAMPLES_KEPT = 5
_FLUSH_EVERY_S = 300.0
_lock = threading.Lock()
_samples: dict[str, deque] = {}
_last_sample: dict[str, float] = {}
_last_flush = 0.0
_loaded_cache: dict | None = None


def _store_path() -> Path:
    return data_dir() / "llm-gpu-measured.json"


def measured_key(instance: dict) -> str:
    return f"{instance.get('runtime') or ''}:{instance.get('alias') or ''}"


def _load_store() -> dict:
    global _loaded_cache
    if _loaded_cache is None:
        try:
            data = json.loads(_store_path().read_text(encoding="utf-8"))
            _loaded_cache = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            _loaded_cache = {}
    return _loaded_cache


def measured_bytes(instance: dict) -> int | None:
    """載せたときの GPU の使用量の実測（バイト）。無いか、実測を使わないランタイムなら None。"""
    from app.models_mgmt import llm_adapters

    if not llm_adapters.measures_memory(str(instance.get("runtime") or "")):
        return None
    row = _load_store().get(measured_key(instance))
    try:
        value = int(row["gpu_bytes"]) if isinstance(row, dict) else 0
    except (KeyError, TypeError, ValueError):
        value = 0
    return value if value > 0 else None


def observe(instance: dict, observed_used_bytes: int, *, now: float | None = None) -> bool:
    """載っている間の GPU の使用量を 1 つ覚える（呼ぶ側は「このモデルだけが GPU に載っている」ときだけ呼ぶ）。
    間隔を置いた最近 5 つの中央値を実測とし、5 分に 1 回までファイルへ書く。覚えたら True。"""
    global _last_flush
    from app.models_mgmt import llm_adapters

    if observed_used_bytes <= 0 or not llm_adapters.measures_memory(str(instance.get("runtime") or "")):
        return False
    key = measured_key(instance)
    if key == ":":
        return False
    moment = time.monotonic() if now is None else now
    with _lock:
        if moment - _last_sample.get(key, -1e9) < _SAMPLE_EVERY_S:
            return False
        _last_sample[key] = moment
        bucket = _samples.setdefault(key, deque(maxlen=_SAMPLES_KEPT))
        bucket.append(int(observed_used_bytes))
        median = int(statistics.median(bucket))
        store = _load_store()
        previous = store.get(key) if isinstance(store.get(key), dict) else {}
        store[key] = {"gpu_bytes": median, "samples": len(bucket), "at": time.time(),
                      "runtime": instance.get("runtime") or ""}
        due = moment - _last_flush >= _FLUSH_EVERY_S or not previous
        if due:
            _last_flush = moment
    if due:
        _flush()
    return True


def _flush() -> None:
    path = _store_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(f".{os.getpid()}.tmp")
        with _lock:
            payload = json.dumps(_load_store(), ensure_ascii=False)
        temp.write_text(payload, encoding="utf-8")
        temp.replace(path)
    except OSError:
        logger.debug("GPU の実測を書けませんでした", exc_info=True)


def reset_for_tests() -> None:
    global _loaded_cache, _last_flush
    with _lock:
        _samples.clear()
        _last_sample.clear()
        _loaded_cache = None
        _last_flush = 0.0


# ---------------------------------------------------------------- ランタイム自身の判定（読むだけ・その場で重い処理をしない）

def strata_row(instance: dict) -> dict | None:
    """登録の Strata モデルに当たる本体の目録の行（前に読んだ写しだけ。subprocess は起こさない）。"""
    family = str(instance.get("family") or "")
    model = str(instance.get("model") or "").casefold()
    if not family or not model:
        return None
    try:
        from app.models_mgmt import strata_live

        rows = strata_live.cached_rows()
    except Exception:  # noqa: BLE001
        return None
    for row in rows or []:
        if str(row.get("family")) == family and str(row.get("model")).casefold() == model:
            return row
    return None


def maya_row(instance: dict) -> dict | None:
    """登録の Maya モデルに当たる probe の行（メモリに覚えた写しだけ）。"""
    alias = str(instance.get("alias") or "")
    try:
        from app.models_mgmt import maya_s

        data = maya_s.catalog_peek()
    except Exception:  # noqa: BLE001
        return None
    for row in (data or {}).get("quants") or []:
        if alias and str(row.get("registered") or "") == alias:
            return row
    return None


def runtime_gpu_need(instance: dict, device_total: int) -> tuple[int, str] | None:
    """ランタイム自身が示す、このモデルが GPU に要る量（バイト・総量で頭打ち）と、その出どころの説明。無ければ None。
    Strata は need_vram_gb（この機械の VRAM に載せる量。足りなければ総量そのもの）、Maya は必要メモリ（RAM と VRAM の合計）を
    総量で頭打ちにした値（足りない分は RAM に置く）。"""
    runtime = str(instance.get("runtime") or "")
    if runtime == "strata":
        row = strata_row(instance)
        value = float((row or {}).get("need_vram_gb") or 0)
        if value > 0:
            return min(int(value * GB), device_total or int(value * GB)), "Strata 本体の need_vram_gb"
    elif runtime == "maya-s":
        row = maya_row(instance)
        value = float((row or {}).get("memory_gb") or 0)
        if value > 0:
            return min(int(value * GB), device_total or int(value * GB)), "Maya の probe の必要メモリ"
    return None


def admission_need(instance: dict, device_total: int, *, heuristic: int, large: bool) -> dict:
    """GPU の受け入れの見積り。

    wanted    載せるときに欲しい量（ピークの見積りの元）。ランタイムの判定 → 実測 → 目安の順。
    floor     これだけあれば一度は載せてみる下限（minimum_bytes の元）。大きなランタイムは実測か決め打ち（heuristic）の小さい方。
    footprint 載っている間に抱える量の見積り（予約の元）。実測 → 目安（ランタイムの判定は総量まで取りがちなので予約には使わない）。
    basis     wanted の出どころ。
    """
    try:
        overridden = float(instance.get("gpu_footprint_gb") or 0) > 0
    except (TypeError, ValueError):
        overridden = False
    measured = None if overridden else measured_bytes(instance)      # 利用者の上書きは実測より強い
    judged = runtime_gpu_need(instance, device_total) if large else None
    if judged is not None:
        wanted, basis, note = judged[0], BASIS_RUNTIME, judged[1]
    elif measured is not None:
        wanted, basis, note = measured, BASIS_MEASURED, "載せたときの GPU の使用量の中央値"
    else:
        wanted, basis, note = heuristic, BASIS_ESTIMATE, "目録・ファイルの大きさからの目安"
    footprint = measured if measured is not None else heuristic
    floor_source = measured if measured is not None else heuristic
    floor = min(floor_source, heuristic if large else floor_source, wanted)
    return {"wanted": int(wanted), "floor": int(floor), "footprint": int(footprint), "basis": basis, "note": note}


# ---------------------------------------------------------------- 目録（画面）の判定

FIT_ORDER = ("fits", "slow", "tight", "no")


def _ram_beside_gpu(ram_gib: float | None, vram_gib: float | None) -> float:
    """GPU に置いた残りを置ける RAM。GPU と RAM が同じメモリの機械（Mac）では、GPU の分を除く。"""
    ram = float(ram_gib or 0)
    return max(0.0, ram - float(vram_gib or 0)) if host.unified_memory else ram


def judge_by_size(size_gib: float | None, ram_gib: float | None, vram_gib: float | None, *, margin: float = 1.15) -> dict:
    """重みを GPU に置くランタイム（Radiance・Sly・llama.cpp）の目安。大きさ×1.15 を VRAM に置き、あふれは RAM へ。
    VRAM に収まれば fits、RAM と合わせて収まれば slow、足りなければ no。VRAM の総量が読めなければ unknown。"""
    if not size_gib or not vram_gib:
        return {"fit": "unknown", "basis": BASIS_UNKNOWN, "need_vram_gib": None, "need_ram_gib": None}
    need = float(size_gib) * margin
    ram_gib = _ram_beside_gpu(ram_gib, vram_gib)
    on_gpu = min(need, float(vram_gib))
    spill = max(0.0, need - on_gpu)
    if spill == 0:
        fit = "fits"
    elif ram_gib and spill <= ram_gib - 10:
        fit = "slow"
    else:
        fit = "no"
    return {"fit": fit, "basis": BASIS_ESTIMATE, "need_vram_gib": round(on_gpu, 1), "need_ram_gib": round(spill, 1)}


def judge_by_total(memory_gib: float | None, ram_gib: float | None, vram_gib: float | None,
                   *, headroom_gib: float = 0.0, basis: str = BASIS_RUNTIME, slow_name: str = "slow") -> dict:
    """必要メモリ（RAM と VRAM の合計の量）を、機械の RAM と VRAM に分けて当てる。
    GPU へ置けるだけ置き、残りを RAM に置く。合計から headroom を引いた量以下なら fits、超えると slow（動くが遅い）か no。"""
    if memory_gib is None or not (ram_gib or vram_gib):
        return {"fit": "unknown", "basis": BASIS_UNKNOWN, "need_vram_gib": None, "need_ram_gib": None}
    on_gpu = min(float(memory_gib), float(vram_gib or 0))
    in_ram = max(0.0, float(memory_gib) - on_gpu)
    capacity = _ram_beside_gpu(ram_gib, vram_gib) + float(vram_gib or 0)
    fit = "fits" if memory_gib <= capacity - headroom_gib else (slow_name if memory_gib <= capacity else "no")
    return {"fit": fit, "basis": basis, "need_vram_gib": round(on_gpu, 1), "need_ram_gib": round(in_ram, 1)}
