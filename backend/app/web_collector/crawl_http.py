"""巡回の HTTP（1 巡回に 1 origin・直列・上限つき）。

- robots.txt とページの印、サイトごとの設定は robots（判定の 1 か所）に聞く。断られたページは取らない。
- 429/503/Retry-After・ロボット確認は巡回全体を止める（待って再試行しない・回避しない）。401/403 は 1 ページの拒否（続いたら呼び出し側が止める）。
- 使った要求数・容量・経過時間は呼び出し側が DB に残し、再開のとき初期値として渡す（中断をまたいで上限が効く）。
- 間隔は interval（既定 2 秒）と robots の求める間隔の長い方。同じサイトへの巡回が重なっても、サイトごとに 1 件ずつ・間隔をあける。
- 読めない種類（Office・書庫など）は、見出しだけを見て本文を落とさない。

転送は同じ origin の中だけ。入口だけは、同じサイトの別の書き方（https・www）への転送を Moved で知らせる。
関所（egress）を必ず通す。取得した bytes は内部処理だけ（共有キャッシュ・原文の配信なし）。
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

import httpx

from app.security.offline import ExternalResearchBlocked, ensure_external_allowed
from app.web_collector import crawl, egress, robots

AGENT = robots.AGENT
MAX_BODY = 20 * 1024 * 1024
MAX_PDF = 60 * 1024 * 1024
MAX_TOTAL = 250 * 1024 * 1024       # 1 回の巡回の全体（再開をまたいで）
MAX_REQUESTS = 400
MAX_SECONDS = 3600                  # 1 回の巡回の実行時間（待ち時間を含む。再開をまたいで）
MAX_REDIRECTS = 5
_READABLE = ("html", "xml", "text/", "pdf", "octet-stream", "gzip")     # octet-stream は中身（%PDF・圧縮した sitemap）で決める

_gates: dict[str, asyncio.Lock] = {}
_last: dict[str, float] = {}        # サイトごとの最後の要求（同じサイトへの巡回が重なっても間隔を守る）


async def _sleep(seconds: float) -> None:
    """巡回の間隔の待ち（試験はここだけを差し替える。asyncio.sleep 全体を差し替えると、ほかの裏の処理の待ちまで数えて揺れた）。"""
    await asyncio.sleep(seconds)


class StopCrawl(Exception):
    def __init__(self, status: str):
        super().__init__(status)
        self.status = status


class Moved(StopCrawl):
    """別の origin への転送。url は転送先（同じサイトの別の書き方なら same=True）。"""

    def __init__(self, url: str, same: bool):
        super().__init__("out_of_scope")
        self.url, self.same = url, same


@dataclass(frozen=True)
class Response:
    url: str
    status: int
    content_type: str = ""
    body: bytes = b""
    location: str = ""
    etag: str = ""
    last_modified: str = ""
    marks: list[str] = field(default_factory=list)      # X-Robots-Tag の見出し


def retry_after_seconds(value: str, now: float | None = None) -> float:
    """Retry-After（秒または HTTP 日付）→ 待つ秒数。読めなければ 1 時間。上限 24 時間。"""
    value = (value or "").strip()
    try:
        seconds = float(value) if value.replace(".", "", 1).isdigit() else parsedate_to_datetime(value).timestamp() - (now or time.time())
    except (TypeError, ValueError, IndexError):
        seconds = 3600.0
    return max(60.0, min(seconds, 86400.0))


def same_site(a: str, b: str) -> bool:
    """https と www. の有無だけが違うか。"""
    return (urlsplit(a).hostname or "").removeprefix("www.") == (urlsplit(b).hostname or "").removeprefix("www.")


class CrawlTransport:
    def __init__(self, root: str, *, policy: egress.Policy | None = None, interval: float = 2.0, requests: int = 0,
                 bytes_: int = 0, elapsed: float = 0.0):
        self.policy = policy or egress.DEFAULT_POLICY
        self.ports = frozenset(self.policy.ports)
        self.root, _ = crawl._url(root, self.ports)
        self.host = urlsplit(self.root).netloc
        self.deadline = time.monotonic() + max(0.0, MAX_SECONDS - elapsed)
        self.started = time.monotonic()
        self.elapsed0 = elapsed
        self.bytes = bytes_
        self.requests = requests
        self.interval = max(1.0, min(float(interval), robots.MAX_DELAY_S))
        self.delay = self.interval
        self.stopped = False
        self.retry_after = 0.0           # 429/503 の Retry-After（秒）。呼び出し側が再開してよい時刻に直す
        self.verdict: robots.Verdict | None = None      # 最後に聞いた判定
        self.sitemaps: tuple[str, ...] | None = None    # robots.txt が示す sitemap（取ってよいページがまだ 1 つも無ければ None）

    @property
    def elapsed(self) -> float:
        return self.elapsed0 + (time.monotonic() - self.started)

    @property
    def forced(self) -> bool:
        """断っていても取ると、利用者がこのサイトに設定しているか。"""
        return self.verdict is not None and self.verdict.mode == "allow"

    def _target(self, parent: str, url: str) -> str:
        target = crawl.scoped_url(self.root, parent, url, self.ports)
        if target is not None:
            return target
        try:
            outside, _ = crawl._url(urljoin(parent, url), self.ports)
        except (ValueError, UnicodeError):
            raise StopCrawl("security_rejected") from None
        raise Moved(outside, same_site(self.root, outside))

    def _remaining(self) -> float:
        remaining = self.deadline - time.monotonic()
        if self.stopped:
            raise StopCrawl("blocked")
        if remaining <= 0 or self.requests >= MAX_REQUESTS:
            raise StopCrawl("budget_exhausted")
        return remaining

    async def pause(self) -> None:
        """次の要求まで間隔をあけ、1 回分を数える。"""
        async with _gates.setdefault(self.host, asyncio.Lock()):
            wait = max(0.0, _last.get(self.host, float("-inf")) + self.delay - time.monotonic())
            if wait >= self._remaining():
                raise StopCrawl("budget_exhausted")
            await _sleep(wait)
            self.requests += 1
            _last[self.host] = time.monotonic()

    async def _allowed(self, url: str) -> None:
        self._remaining()
        self.verdict = await robots.verdict(url, policy=self.policy)
        if self.verdict.fetched:
            self.requests += 1
            _last[self.host] = time.monotonic()
        if not self.verdict.allowed:
            raise StopCrawl("robots_denied")
        self.sitemaps = self.verdict.sitemaps
        self.delay = max(self.interval, min(self.verdict.delay, robots.MAX_DELAY_S))

    async def _request(self, client: httpx.AsyncClient, url: str, headers: dict) -> Response:
        ensure_external_allowed("Web 巡回")
        await self.pause()
        async with client.stream("GET", url, headers=headers) as r:
            if r.status_code in (429, 503) or r.headers.get("retry-after"):
                # 待って再試行しない。巡回全体を止め、呼び出し側が再開してよい時刻を DB に残す
                self.stopped = True
                self.retry_after = retry_after_seconds(r.headers.get("retry-after", ""))
                raise StopCrawl("blocked")
            if r.status_code in (301, 302, 303, 307, 308):
                return Response(url, r.status_code, location=r.headers.get("location", ""))
            if r.status_code != 200:
                return Response(url, r.status_code)
            ctype = r.headers.get("content-type", "")
            if ctype and not any(k in ctype.casefold() for k in _READABLE):
                raise StopCrawl("unsupported")
            limit = min(MAX_PDF if "pdf" in ctype.casefold() or urlsplit(url).path.lower().endswith(".pdf") else MAX_BODY, MAX_TOTAL - self.bytes)
            if limit <= 0:
                raise StopCrawl("budget_exhausted")
            declared = r.headers.get("content-length", "")
            if declared.isdecimal() and int(declared) > limit:
                raise StopCrawl("too_large")
            data = bytearray()
            async for chunk in r.aiter_bytes():
                self.bytes += len(chunk)
                if len(data) + len(chunk) > limit:
                    raise StopCrawl("too_large")
                data.extend(chunk)
            return Response(url, 200, ctype, bytes(data), etag=r.headers.get("etag", ""), last_modified=r.headers.get("last-modified", ""),
                            marks=[v for k, v in r.headers.multi_items() if k.lower() == "x-robots-tag"])

    async def get(self, url: str, *, etag: str = "", last_modified: str = "") -> Response:
        """1 URL の取得。停止・拒否は StopCrawl（status つき）。自動再試行なし。
        etag・last_modified（前の回の値）を渡すと、変わっていないページは 304 だけで済む。"""
        ensure_external_allowed("Web 巡回")
        target = self._target(self.root, url)
        conditional = {k: v for k, v in (("If-None-Match", etag), ("If-Modified-Since", last_modified)) if v}
        try:
            async with asyncio.timeout(min(self._remaining(), self.delay * 2 + 180)):
                async with egress.guarded_client(timeout=15, policy=self.policy, headers={"User-Agent": AGENT}) as client:
                    for _ in range(MAX_REDIRECTS + 1):
                        await self._allowed(target)
                        response = await self._request(client, target, conditional)
                        if response.status in (301, 302, 303, 307, 308):
                            target = self._target(target, response.location)
                            continue
                        if response.status in (401, 403):
                            raise StopCrawl("blocked")
                        if response.status == 200 and "html" in response.content_type.casefold() and len(response.body) < 60_000:
                            from app.web_collector import fetch

                            text = fetch._decode(response.body, response.content_type)
                            if fetch.is_challenge(text, fetch.visible_text(text)):
                                self.stopped = True
                                self.retry_after = 3600.0
                                raise StopCrawl("captcha")
                        return response
                    raise StopCrawl("http_error")
        except (egress.EgressRejected, ExternalResearchBlocked) as exc:
            raise StopCrawl("security_rejected") from exc
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise StopCrawl("timeout") from exc
        except (httpx.HTTPError, OSError) as exc:
            raise StopCrawl("http_error") from exc
