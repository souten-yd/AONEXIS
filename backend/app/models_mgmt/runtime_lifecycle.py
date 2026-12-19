"""ワークフローの LLM・AI 補助ノードが、生成の前に管理中のローカルランタイムを起こす入口。

HTTP 接続失敗を待ってから推測で再試行せず、生成前にこの境界を呼ぶ。起こす先は
`local_llm.ensure_ready_by_base_url`（llama.cpp・Strata・Maya・Radiance・Sly-Radiance）。
外部の endpoint は素通しする。大型モデルの載せ替え・解放（`large_model_lifecycle`）とは別物。
"""
from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

from app.models_mgmt import local_llm


class RuntimeStartupError(RuntimeError):
    """管理runtimeの起動またはモデルロードに失敗した。"""


_locks: dict[str, asyncio.Lock] = {}


async def ensure_managed_runtime_ready(base_url: str, *, timeout_seconds: float = 240) -> None:
    """base_url が管理対象のローカルランタイム（llama.cpp・Strata・Maya・Radiance）なら起動・ロードまで待つ。

    以前は llama.cpp しか見ず、停止中の Strata などは接続失敗になった（段 1・R4）。
    管理外の宛先（クラウド・未登録のポート）は触らずに通す。
    """
    timeout = max(10.0, min(float(timeout_seconds), 600.0))
    try:
        port = urlsplit(base_url).port
        host = (urlsplit(base_url).hostname or "").lower()
    except ValueError:
        return
    if host not in {"127.0.0.1", "localhost", "::1"} or not port:
        return
    instance = await asyncio.to_thread(local_llm.instance_for_port, port)
    if instance is None:
        return
    try:
        ready = await local_llm.ensure_ready_by_base_url(base_url, timeout_seconds=int(timeout))
    except Exception as exc:
        raise RuntimeStartupError(f"{instance.get('runtime')}の自動起動に失敗しました: {exc}") from exc
    if not ready:
        raise RuntimeStartupError(f"{instance.get('runtime')}の自動起動またはモデル読み込みが時間内に完了しませんでした")


async def ensure_chat_model_ready(
    base_url: str,
    model: str,
    *,
    timeout_seconds: float = 240,
) -> dict[str, str | bool]:
    """管理対象なら起動・ロード完了まで待ち、外部endpointなら変更しない。"""
    timeout = max(10.0, min(float(timeout_seconds), 600.0))
    key = f"{base_url.rstrip('/')}::{model}"
    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        await ensure_managed_runtime_ready(base_url, timeout_seconds=timeout)
        return {"managed": False, "runtime": "external", "ready": True}
