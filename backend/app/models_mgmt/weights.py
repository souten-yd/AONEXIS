"""登録したモデルの重み（ファイル・フォルダ）が、いま手元にあるかの判定（唯一の場所）。

どのランタイム（llama.cpp・Strata・Maya・Radiance・Sly-Radiance）も、登録の `model_path` を持つ。
利用者がディスクを整理して重みを消すと、登録だけが残り、選択肢・auto・先読み・載せ替えの対象になって
読み込みに失敗し、スマホへ「モデルを起動できませんでした」が出ていた（2026-12-20 qwen3.8-27b-radiance）。

ここで一度判定し、`local_llm.list_instances` が各登録に `weights_missing` / `weights_reason` を付ける。
選ぶ・載せる側はその印を読むだけ（別に stat しない）。登録は自動では消さない
（ディスクが一時的に外れただけのときに消さないため。消すのは利用者の操作）。

model_path が空の登録（初回に自動で取得する Strata など）は「不明」として扱い、欠けているとは言わない。
"""
from __future__ import annotations

import os
from pathlib import Path

MISSING = "missing"          # 保存先は見えているが、重みが無い（整理で消えた）
UNREACHABLE = "unreachable"  # 保存先のディスクそのものが見えない（外れている・未マウント）

MISSING_MESSAGE = "重みのファイルがありません。登録を消すか、ファイルを戻してください"
UNREACHABLE_MESSAGE = "重みの保存先のディスクが見えません。ディスクをつなぎ直してください（登録は消していません）"


def state(model_path: str) -> str:
    """"" （ある・または不明）/ MISSING / UNREACHABLE。存在の確認は 1 回の stat（無いときだけ保存先を見る）。"""
    raw = str(model_path or "").strip()
    if not raw:
        return ""
    try:
        path = Path(raw)
        if path.exists():
            return ""
        parts = path.parts
        if len(parts) >= 2 and path.is_absolute():
            top = Path(parts[0], parts[1])
            # 最上位（/data2tb など）が無い、または空のまま（未マウントのマウント先）なら、重みが消えたのではなくディスクが見えない。
            if not top.is_dir() or not any(True for _ in os.scandir(top)):
                return UNREACHABLE
        return MISSING
    except OSError:
        return UNREACHABLE


def usable(item: dict) -> bool:
    """選択肢・auto・先読み・載せ替えに入れてよいか。重みが無くても、いま載っている（動いている）ものは使える。"""
    return not (item.get("weights_missing") and not item.get("loaded"))


def annotate(item: dict) -> dict:
    """登録の 1 件へ `weights_missing`（使えない）と `weights_reason` を付ける。"""
    current = state(str(item.get("model_path") or ""))
    item["weights_missing"] = bool(current)
    item["weights_state"] = current
    item["weights_reason"] = {MISSING: MISSING_MESSAGE, UNREACHABLE: UNREACHABLE_MESSAGE}.get(current, "")
    return item
