"""Prefill and generation speed for engines that expose no llama.cpp-style /metrics.

llama.cpp reports its own throughput; Strata, Maya-S and Radiance do not report the same way.
ControlDeck relays every request to them (the gateway and the internal provider), so it can time
them itself: prefill = prompt tokens / time to the first streamed token, generation = generated
tokens / time after it. Keyed by the engine's port. Only in memory; display only.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

_lock = threading.Lock()


@dataclass
class _Request:
    port: int
    started: float = field(default_factory=time.monotonic)
    first_at: float | None = None
    thinking: bool = False
    events: int = 0          # streamed deltas: ~tokens while a request is running
    prefill: tuple[int, int] | None = None  # (読んだ, 全部) トークン。エンジンが流す注釈 ": prefill 1024/8192"
    timings: dict | None = None  # the engine's own, when its stream carries them
    local: bool = True           # a local engine (counts as "an LLM is working" for electricity)
    trace: tuple | None = None   # (caller, kind, model, wait_ms, swapped): 使用の記録（llm_trace）。None なら記録しない


@dataclass
class _Last:
    prefill_tps: float = 0.0
    decode_tps: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    at: float = 0.0
    model: str = ""          # この速さを出したモデル（記録を頼まれた要求だけ）


_active: dict[int, list[_Request]] = {}
_last: dict[int, _Last] = {}
_last_end = 0.0  # monotonic time the last request ended (any port)


def busy_during(since: float | None) -> bool:
    """Was any local LLM request running between `since` (monotonic) and now? The electricity
    accumulator asks this every sample to count the PC's power while an LLM was working."""
    with _lock:
        if any(r.local for rows in _active.values() for r in rows):
            return True
        return since is not None and _last_end >= since


def busy_now() -> bool:
    with _lock:
        return any(r.local for rows in _active.values() for r in rows)


def local_active() -> int:
    """いま走っている手元の LLM の要求の数（翻訳キューが「対話が使っているか」を知るのに読む）。"""
    with _lock:
        return sum(1 for rows in _active.values() for r in rows if r.local)


def begin(port: int, *, local: bool = True, caller: str = "", kind: str = "", model: str = "",
          wait_ms: float = 0.0, swapped: bool = False) -> _Request:
    """`local=False` for a request that leaves the PC (an external model through the gateway):
    it is timed like the others but never counted as a local LLM working.

    `kind` を渡すと、終わったときに llm_trace へ「呼び出し元・モデル・トークン・時間・載せ替え」を 1 件足す
    （メモリの集計表だけ。書き込みは負荷の記録が 1 分ごとにまとめる）。`caller` が空なら呼び出しの階層から決める。"""
    request = _Request(port=int(port), local=bool(local))
    if kind and local:
        from app.models_mgmt import llm_trace

        request.trace = (caller or llm_trace.infer_caller(), kind, model, float(wait_ms), bool(swapped))
    with _lock:
        _active.setdefault(request.port, []).append(request)
    return request


def delta(request: _Request, *, thinking: bool) -> None:
    """One streamed piece of text arrived."""
    if request.first_at is None:
        request.first_at = time.monotonic()
    request.thinking = thinking
    request.events += 1


def end(request: _Request, usage: dict | None = None, timings: dict | None = None) -> None:
    """Close a request. An engine's own `timings` (llama-server's shape, which Radiance returns)
    win over ControlDeck's estimate; a non-streamed reply without them gives an overall rate."""
    global _last_end
    now = time.monotonic()
    with _lock:
        rows = _active.get(request.port, [])
        if request in rows:
            rows.remove(request)
        if request.local:
            _last_end = now
        prompt = completion = 0
        if isinstance(usage, dict):
            prompt = int(usage.get("prompt_tokens") or 0)
            completion = int(usage.get("completion_tokens") or 0)
        completion = completion or request.events
        last = _last.setdefault(request.port, _Last())
        if isinstance(timings, dict) and (timings.get("predicted_per_second") or timings.get("prompt_per_second")):
            last.prefill_tps = float(timings.get("prompt_per_second") or last.prefill_tps)
            last.decode_tps = float(timings.get("predicted_per_second") or last.decode_tps)
        elif request.first_at is None and completion > 1:
            last.decode_tps = completion / max(1e-3, now - request.started)
        elif request.first_at is not None:
            ttft = max(1e-3, request.first_at - request.started)
            gen_time = max(1e-3, now - request.first_at)
            if prompt:
                last.prefill_tps = prompt / ttft
            if completion > 1:
                last.decode_tps = (completion - 1) / gen_time
        last.prompt_tokens, last.completion_tokens, last.at = prompt, completion, now
        last.model = request.trace[2] if request.trace else ""
    if request.trace is not None:
        from app.models_mgmt import llm_trace

        caller, kind, model, wait_ms, swapped = request.trace
        llm_trace.record_call(caller, kind, model or str(request.port), prompt_tokens=prompt, completion_tokens=completion,
                              duration_ms=(now - request.started) * 1000, wait_ms=wait_ms, swapped=swapped)


def activity() -> tuple[int, float]:
    """(いま走っている要求の数, 生成中の要求の合計 tok/s)。負荷の記録が数秒ごとに読む（軽い）。"""
    now = time.monotonic()
    with _lock:
        rows = [r for rs in _active.values() for r in rs]
    tps = 0.0
    for r in rows:
        if r.first_at is not None and r.events > 1 and now - r.first_at > 0.5:
            tps += (r.events - 1) / (now - r.first_at)
    return len(rows), tps


def reading(model: str) -> tuple[int, int] | None:
    """このモデルがいま読んでいる長い入力の (読んだ, 全部) トークン。待つ画面が進み具合を出すのに使う。

    同じモデルで 2 件以上が動いている時は、どちらの数か分からないので出さない。"""
    with _lock:
        rows = [r for rows in _active.values() for r in rows if r.trace and r.trace[2] == model]
        return rows[0].prefill if len(rows) == 1 and rows[0].first_at is None else None


def last_speed(port: int, model: str) -> float | None:
    """このモデルが、直前の 1 件を書いた速さ（tok/s）。まだ測れていない・別のモデルの値なら None。"""
    with _lock:
        last = _last.get(int(port))
        return last.decode_tps if last and last.model == model and last.decode_tps > 0 else None


def snapshot(port: int) -> dict:
    """What the capacity view shows for one engine."""
    now = time.monotonic()
    with _lock:
        rows = list(_active.get(int(port), []))
        last = _last.get(int(port), _Last())
    prefilling = [r for r in rows if r.first_at is None]
    generating = [r for r in rows if r.first_at is not None]
    live = 0.0
    for r in generating:
        elapsed = now - (r.first_at or now)
        if elapsed > 0.5 and r.events > 1:
            live += (r.events - 1) / elapsed
    phase = ("prefill" if prefilling and not generating
             else "think" if any(r.thinking for r in generating)
             else "generate" if generating else "idle")
    reading = next((r.prefill for r in prefilling if r.prefill), (0, 0))
    return {
        "prefill_done_tokens": reading[0], "prefill_total_tokens": reading[1],
        "busy": len(rows), "prefilling": len(prefilling), "phase": phase,
        "tokens_per_second": round(live if generating else last.decode_tps, 1),
        # 1 本あたり: 生成中の本数で割る（以前は常に直前の 1 件の値で、2 本同時のときも「1本あたり」に
        # 前の会話の速さを出していた）。生成していなければ直前の値。
        "tokens_per_second_single": round(live / len(generating) if generating and live > 0 else last.decode_tps, 1),
        "prefill_tokens_per_second": round(last.prefill_tps, 1),
        "last_prompt_tokens": last.prompt_tokens, "last_completion_tokens": last.completion_tokens,
    }


def feed_sse(request: _Request, chunk: bytes, buffer: bytearray) -> dict | None:
    """Read relayed SSE bytes (a chunk may hold several events, or part of one).

    Returns the usage object when the stream carried one. Never changes what is relayed.
    """
    import json

    buffer.extend(chunk)
    usage = None
    while b"\n" in buffer:
        line, _, rest = bytes(buffer).partition(b"\n")
        buffer[:] = rest
        if line.startswith(b": prefill "):
            done, _, total = line[10:].strip().partition(b"/")
            if done.isdigit() and total.isdigit():
                request.prefill = (int(done), int(total))
            continue
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if not data or data == b"[DONE]":
            continue
        try:
            item = json.loads(data)
        except ValueError:
            continue
        if isinstance(item.get("usage"), dict):
            usage = item["usage"]
        if isinstance(item.get("timings"), dict):
            request.timings = item["timings"]
        try:
            piece = item["choices"][0]["delta"]
        except (KeyError, IndexError, TypeError):
            continue
        if isinstance(piece, dict):
            if piece.get("reasoning_content"):
                delta(request, thinking=True)
            elif piece.get("content"):
                delta(request, thinking=False)
    return usage


def context_from_metrics(data: object) -> int | None:
    """Tokens in the context from a Strata / Maya-S `/metrics` reply: the running request's prompt and
    what it generated so far, else the last finished request's. None when the reply says neither."""
    if not isinstance(data, dict):
        return None

    def num(value: object) -> int:
        return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0

    live = data.get("live") if isinstance(data.get("live"), dict) else {}
    prompt = num(live.get("prompt_total")) or num(live.get("prompt_tokens"))
    if prompt:
        return prompt + num(live.get("generated"))
    requests = data.get("requests") if isinstance(data.get("requests"), list) else []
    last = requests[0] if requests and isinstance(requests[0], dict) else None
    if last:
        prompt = num(last.get("prompt_total")) or num(last.get("prompt_tokens"))
        if prompt:
            return prompt + num(last.get("output_tokens"))
    return None


def speeds_from_metrics(data: object) -> dict:
    """Strata / Maya-S の `/metrics` が自分で測った速さ。ControlDeck が中継の時間から推すより正確。

    推す方法には 2 つの誤りがある。(1) 前処理: 中継した「プロンプト全体 ÷ 最初の 1 文字までの時間」は、
    キャッシュから読んだ分も数えるので、長い会話ほど実際より大きく出る。エンジンは「実際に読んだトークン
    ÷ 読んだ時間（prompt_ms）」を持っている。(2) 生成: 流れてきた塊の数を数えると、先読み（MTP）で
    1 塊に複数トークンが入る分だけ少なく出る。エンジンは数えたトークンで速さを出している。

    返す値: live（生成中の 1 本あたり tok/s。生成していなければ 0）・decode（直前の 1 件の生成速度）・
    prefill（直前の 1 件の前処理速度）。分からない値は 0。
    """
    out = {"live": 0.0, "decode": 0.0, "prefill": 0.0}
    if not isinstance(data, dict):
        return out

    def num(value: object) -> float:
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0

    live = data.get("live") if isinstance(data.get("live"), dict) else {}
    if str(live.get("state") or "") == "generating":
        out["live"] = num(live.get("tok_s"))
    requests = data.get("requests") if isinstance(data.get("requests"), list) else []
    for item in requests:      # 新しい順。速さが測れた最初の 1 件（1 トークンだけの試し打ちは測れない）
        if not isinstance(item, dict):
            continue
        if not out["decode"]:
            out["decode"] = num(item.get("decode_tok_s"))
        read, ms = num(item.get("prompt_read")), num(item.get("prompt_ms"))
        if not out["prefill"] and read > 0 and ms > 0:
            out["prefill"] = read / (ms / 1000.0)
        if out["decode"] and out["prefill"]:
            break
    return out


def last_context(port: int) -> int | None:
    """The last relayed request's prompt + output on this port (engines without their own metrics)."""
    with _lock:
        last = _last.get(int(port))
    if last is None or not last.prompt_tokens:
        return None
    return last.prompt_tokens + last.completion_tokens
