"""モデルごとの設定「この PC では動かさない（別の機械＝ノードだけで使う）」。2026-12-20 利用者。

背景: 推論 PC を別の用途に使いたいとき、重いモデル（例: Strata 版 Qwen4 Balanced）の仕事をゲーム PC などのノードへ任せる。
ノードがゲーム中・応答なしで外れたとき、従来の振り分けは「この機械」へ落ちてモデルを自動で載せ、GPU を使ってしまう。

入にしたモデルは:
  - ゲートウェイ（node_router.plan_sync）が、この機械のインスタンスを候補に入れない。ノードが全部使えなければ 503（Retry-After）を返す。
  - local_llm.ensure_ready が、この機械では起こさない（要求による自動起動をしない。利用者が Models から手で起動するのは妨げない）。
  - ControlDeck 内部の生成・Add-on 用 AI も、実インスタンスを直に叩かずゲートウェイ（ノード）経由にする（gateway.resolve_internal_target・addon_runtime/ai）。
守る資料（is_hand）の決まりは変えない（守る資料は手元のノードだけ・クラウドへ逃がさない）。既定は切。
置き場: data_dir/model-node-only.json（{"aliases": [...]}）。alias はランタイムをまたいで一意。
"""
from __future__ import annotations

import json
import os
import re
import threading

from app.config import data_dir

_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_lock = threading.Lock()


class NodeOnlyError(ValueError):
    pass


def _path():
    return data_dir() / "model-node-only.json"


def _read() -> set[str]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    rows = data.get("aliases") if isinstance(data, dict) else None
    return {str(a) for a in rows if isinstance(a, str)} if isinstance(rows, list) else set()


def is_on(model: str) -> bool:
    return bool(model) and model in _read()


def via_nodes(model: str) -> bool:
    """この PC の実インスタンスを通さず、ノード（ゲートウェイの振り分け）へ回すモデルか。
    node-only を入にした登録済みモデルに加え、この PC に登録が無く手元のノードだけが持つモデル（例: ゲーム PC の Radiance 版）。"""
    if not model:
        return False
    if is_on(model):
        return True
    from app.models_mgmt import local_llm, nodes

    return local_llm.find(model) is None and nodes.hand_serves(model)


def aliases() -> list[str]:
    return sorted(_read())


def set_flag(alias: str, enabled: bool) -> bool:
    if not _ALIAS.fullmatch(alias or ""):
        raise NodeOnlyError("モデル名が正しくありません")
    with _lock:
        current = _read()
        if enabled:
            current.add(alias)
        else:
            current.discard(alias)
        path = _path()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"aliases": sorted(current)}, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    return enabled
