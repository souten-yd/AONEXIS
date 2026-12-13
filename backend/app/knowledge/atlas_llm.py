"""Atlas の LLM の呼び口（ゲートウェイと runtime_provider だけ。httpx で直に呼ばない）。

- 宛先は doc_translate.target_for（手元の LLM だけ。model が空なら Models の既定）。要求は local_only=True で、require_local_target を通らない宛先へは行かない。
  公開の本（保護期間満了）はクラウドの安いモデルも使えるが、**既定は手元のモデル**で、この版にクラウドの道は無い（手元の本・守る資料を誤って出さないため）。
- 前景（対話・調査）に道を譲る: others_active() が 0 になるまで待つ（wait_idle）。自分の要求は数えない。
- 試験はこのモジュールの ask・embed_texts を差し替える（本物の LLM を呼ばない）。
"""
from __future__ import annotations

import asyncio
import json
import re
import time

IDLE_SECONDS = 20.0          # 前景が使っていない状態がこれだけ続いたら動く
POLL_SECONDS = 1.0
_own = 0
_last_busy: float | None = None      # 前景が最後に LLM を使っていたのを見た時刻（monotonic）


class AtlasLlmError(RuntimeError):
    pass


class _NoRequest:
    async def is_disconnected(self) -> bool:
        return False


def others_active() -> int:
    """自分以外の手元の LLM の要求の数（対話・調査・ほかの機能）。"""
    from app.models_mgmt import live_stats

    return max(0, live_stats.local_active() - _own)


def quiet_seconds() -> float:
    """前景が LLM を使わなくなってからの秒数（いま使っていれば 0。1 度も見ていなければ無限＝すぐ動ける）。"""
    global _last_busy
    if others_active() > 0:
        _last_busy = time.monotonic()
        return 0.0
    return float("inf") if _last_busy is None else time.monotonic() - _last_busy


async def wait_idle(*, max_wait: float = 0.0, idle: float | None = None, poll: float | None = None) -> bool:
    """前景が LLM を使っていない時間が idle 秒続くまで待つ。max_wait 秒で諦めて False（0 は待たずに見るだけ）。"""
    idle = IDLE_SECONDS if idle is None else idle
    poll = POLL_SECONDS if poll is None else poll
    deadline = time.monotonic() + max_wait
    while True:
        if quiet_seconds() >= idle:
            return True
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(min(poll, max(0.01, deadline - time.monotonic())))


async def ask(system: str, user: str, *, max_tokens: int = 2048, model: str = "", meter=None, temperature: float = 0.1) -> str:
    """手元の LLM へ 1 回。返事の文字列（前後の空白を除く）。meter があれば呼び出し数と文字数を数える。"""
    global _own
    from app.addon_runtime.ai import _complete_with_host_admission
    from app.knowledge import doc_translate
    from app.models_mgmt.runtime_provider import RuntimeChatRequest

    target = await doc_translate.target_for(model)
    req = RuntimeChatRequest(base_url=target.base_url, model=target.model, messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                             temperature=temperature, max_tokens=max_tokens, thinking=False, disable_thinking=True, timeout_seconds=900, local_only=True)
    _own += 1
    try:
        answer, _ = await _complete_with_host_admission(target, req, _NoRequest())
    except Exception as exc:  # noqa: BLE001
        raise AtlasLlmError(f"{type(exc).__name__}: {str(exc)[:160]}") from exc
    finally:
        _own = max(0, _own - 1)
    out = (answer or "").strip()
    if meter is not None:
        meter.llm(len(system) + len(user), len(out))
    return out


def model_name(model: str = "") -> str:
    return model or "local"


async def embed_texts(texts: list[str]) -> tuple[list[list[float]], str]:
    """既存の埋め込みの道（rag.embed → ゲートウェイ・ループバックだけ）。(ベクトルの列, モデル名)。"""
    from app.workflows import rag

    cfg = rag._merged({})  # noqa: SLF001
    vectors = await rag._embed_batched(list(texts), cfg, "")  # noqa: SLF001
    return [[round(float(x), 5) for x in v] for v in vectors], str(cfg["embed_model"])


def parse_json(answer: str) -> dict:
    """返事から JSON のオブジェクトを取り出す（コードフェンスや前置きがあってよい）。読めなければ ValueError。"""
    text = re.sub(r"^```(?:json)?|```$", "", (answer or "").strip(), flags=re.M).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("返事から JSON を読み取れませんでした")
    data = json.loads(text[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("返事が JSON のオブジェクトではありません")
    return data
