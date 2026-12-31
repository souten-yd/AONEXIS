"""回数の制限（プロセスの中だけ。すべり窓）。ここ 1 つだけ。

- `api_rate_limiter`: 接続元ごとの呼び出しの数。通すたびに数える（`check`）。
- `failed_attempts`: ログイン・パスワード・電源の確かめ直しなどの、失敗した回数。通すかを見てから（`allows`）、失敗だけ数え（`record`）、
  成功したら忘れる（`reset`）。

リバースプロキシのheaderを無条件に信用せず、ASGI serverが確定した直接peerだけをkeyにする。
"""
from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Hashable


class _Bucket:
    __slots__ = ("events", "window")

    def __init__(self) -> None:
        self.events: deque[float] = deque()
        self.window = math.inf                  # この鍵を最後に見たときの窓。まだ見ていない物は、古さでは捨てない


class SlidingWindowRateLimiter:
    def __init__(self, *, max_keys: int = 20_000) -> None:
        self._buckets: dict[Hashable, _Bucket] = {}
        self._lock = threading.Lock()
        self._max_keys = max_keys

    def check(self, scope: str, key: str, limit: int, *, window_seconds: float = 60, now: float | None = None) -> tuple[bool, int]:
        """(通してよいか, あと何秒待つか)。通す分は数える。"""
        current = time.monotonic() if now is None else now
        with self._lock:
            events = self._recent((scope, key), window_seconds, current)
            if len(events) >= limit:
                return False, max(1, int(window_seconds - (current - events[0]) + 0.999)) if events else 1
            events.append(current)
            self._prune((scope, key), current)
            return True, 0

    def allows(self, key: str, max_attempts: int, window_seconds: float) -> bool:
        """窓の中の記録が上限より少ないか。数えない。"""
        with self._lock:
            now = time.monotonic()
            if key not in self._buckets:
                return max_attempts > 0
            return len(self._recent(key, window_seconds, now)) < max_attempts

    def record(self, key: str) -> None:
        with self._lock:
            now = time.monotonic()
            self._buckets.setdefault(key, _Bucket()).events.append(now)
            self._prune(key, now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._buckets.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._buckets.clear()

    def __len__(self) -> int:
        return len(self._buckets)

    def _recent(self, key: Hashable, window: float, now: float) -> deque[float]:
        bucket = self._buckets.setdefault(key, _Bucket())
        bucket.window = window
        while bucket.events and bucket.events[0] <= now - window:
            bucket.events.popleft()
        return bucket.events

    def _prune(self, keep: Hashable, now: float) -> None:
        """鍵を増やし続けられても、メモリを決まった大きさに戻す。窓の外に出た物から、足りなければ記録の古い順に捨てる。"""
        if len(self._buckets) <= self._max_keys:
            return
        for key in [k for k, b in self._buckets.items() if k != keep and (not b.events or b.events[-1] <= now - b.window)]:
            del self._buckets[key]
        for key in sorted((k for k in self._buckets if k != keep), key=lambda k: self._buckets[k].events[-1])[:max(0, len(self._buckets) - self._max_keys)]:
            del self._buckets[key]


api_rate_limiter = SlidingWindowRateLimiter()
failed_attempts = SlidingWindowRateLimiter()
