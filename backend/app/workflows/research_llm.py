"""Deep Research の LLM 呼び出しの共通部品（JSON の返事を確実に得る）。

research_compare（表）と research_concepts（つながりの図）が call_json を、ほかの段は parse_json と obj を使う。
OpenRouter の DeepSeek は思考を切れず、返事の上限を思考で使い切って空の返事（finish=length）を返すことがある。
そのため max_tokens を大きく取り、空・読めない返事は枠を広げて再試行する。
"""
from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

Complete = Callable[..., Awaitable[str]]


def parse_json(text: str) -> Any:
    decoder = json.JSONDecoder()
    for m in re.finditer(r"[\{\[]", text or ""):
        try:
            return decoder.raw_decode(text[m.start():])[0]
        except json.JSONDecodeError:
            continue
    raise ValueError("JSON がありません")


def obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "additionalProperties": False, "required": required, "properties": props}


JSON_TOKENS = 12000     # 思考を切れないモデル（OpenRouter の DeepSeek は disable_thinking が効かず思考に 2,500〜4,000 トークンを使う）でも、
                        # 思考で使い切って返事が空（finish=length）にならない余裕。2026-12-18 本番の実測: 4000 では抜き取りの約半分が空だった


LLM_CALL_TIMEOUT = 600.0    # 1 回の呼び出しの上限（秒）。この部品は思考つきで最大 12,000〜24,000 トークンを書かせる。手元の Qwen4 は
                            # 毎秒約 70 トークン（memory: strata-ud-iq4-xs）なので 24,000 トークンで約 340 秒。正常な長い返事を打ち切らないよう
                            # その約 1.8 倍にした（180 秒では正常な呼び出しまで切って 3 回やり直してしまう）。2026-12-18、中継が止まると上限なしで
                            # 長く待った（docs/ISSUES.md）。超えたら、その 1 回を失敗として再試行・打ち切り（None）の流れに乗せる（調査は止めず、表の欄が「不明」になるだけ）


async def call_json(complete: Complete, name: str, schema: dict, system: str, user: str, max_tokens: int, errors: list[str] | None = None,
                    timeout: float | None = None) -> Any:
    """JSON の返事を得る。response_format（json_schema）を付けて呼ぶ（本番の complete は、本文の呼び出しも含めて思考を切る。切る指示を送れない相手には、思考の分の枠を足す）。
    空・読めない返事・呼び出しの失敗は最大 2 回再試行する（上流の返事が確率的に空になる: 2026-12-18 本番の試し）。
    再試行では temperature を変え、2 回目は max_tokens を 1.5 倍、最後は response_format なしで 2 倍にして呼ぶ。読めなければ None（理由はすべて errors に残す）。"""
    rf = {"type": "json_schema", "name": name, "schema": schema, "strict": True}
    plans = ((None, rf, max_tokens), (0.7, rf, int(max_tokens * 1.5)), (1.0, None, max_tokens * 2))     # 思考で使い切った空には、枠を広げて再試行
    limit = LLM_CALL_TIMEOUT if timeout is None else timeout
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    for attempt, (temperature, fmt, tokens) in enumerate(plans, 1):
        kwargs: dict[str, Any] = {"max_tokens": tokens, "response_format": fmt}
        if temperature is not None:
            kwargs["temperature"] = temperature
        try:
            try:
                raw = await asyncio.wait_for(complete(messages, **kwargs), limit)
            except TypeError:       # temperature を受け取らない complete は、そのまま呼び直す
                kwargs.pop("temperature", None)
                raw = await asyncio.wait_for(complete(messages, **kwargs), limit)
        except asyncio.TimeoutError:
            if errors is not None:
                errors.append(f"{name}: {attempt} 回目 LLM の返事が {limit:g} 秒以内に来ませんでした（打ち切り）")
            continue
        except Exception as exc:  # noqa: BLE001
            if errors is not None:
                errors.append(f"{name}: {attempt} 回目 LLM の呼び出しに失敗（{type(exc).__name__}）")
            continue
        try:
            return parse_json(raw)
        except ValueError:
            if errors is not None:
                what = "空の返事" if not str(raw or "").strip() else f"JSON を読めませんでした（返事の先頭: {str(raw)[:80]!r}）"
                errors.append(f"{name}: {attempt} 回目 {what}")
    return None
