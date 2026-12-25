"""W3b: 巡回の HTTP 境界（1 crawl に 1 origin・直列・上限つき）。

下書き（feat/web-collector-w3b-guarded-http）から取り込み、次を直した:
- robots の解析器は 2 段（専用 venv の Protego → 無ければ既存の robots.allowed ＋ Crawl-delay の読み取り）。下書きは未導入なら全拒否だった。
- 429/503/Retry-After・CAPTCHA は crawl 全体を止める（待って再試行しない・回避しない）。401/403 は 1 ページの拒否で止めない（呼び出し側が数える）。
- 使った要求数・容量・経過時間は呼び出し側が DB に残し、再開のとき初期値として渡す（セッションをまたいで上限が効く）。
- ドメインごとの間隔は interval（既定 2 秒・Crawl-delay が大きければそれ）。robots.txt の取得も同じ間隔を守る。

robots とページの全リダイレクトは同一 origin に限り、egress（関所）を必ず通す。取得した bytes は内部処理だけ（共有キャッシュ・原文の配信なし）。
"""
from __future__ import annotations

import asyncio
import json
import math
import re
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Awaitable, Callable


async def _sleep(seconds: float) -> None:
    """巡回の間隔の待ち（試験はここだけを差し替える。asyncio.sleep 全体を差し替えると、ほかの裏の処理の待ちまで数えて揺れた）。"""
    await asyncio.sleep(seconds)

import httpx

from app.security.offline import ExternalResearchBlocked, ensure_external_allowed
from app.platforms import host
from app.web_collector import crawl, egress, robots
from app.web_collector.extract import watch_memory

AGENT = robots.AGENT
MAX_BODY = 20 * 1024 * 1024
MAX_ROBOTS = 500_000
MAX_TOTAL = 250 * 1024 * 1024       # crawl 全体（再開をまたいで）
MAX_REQUESTS = 400
MAX_SECONDS = 3600                  # crawl 全体の実行時間（待ち時間を含む。再開をまたいで）
MAX_REDIRECTS = 5
MAX_DELAY = 30.0                    # robots の Crawl-delay がこれより長いサイトは巡回しない
WORKER = Path(__file__).with_name("crawl_robots_worker.py")
Parser = Callable[[str, str], Awaitable[tuple[bool, float]]]


class StopCrawl(Exception):
    def __init__(self, status: str):
        super().__init__(status)
        self.status = status


@dataclass(frozen=True)
class Response:
    url: str
    status: int
    content_type: str
    body: bytes
    location: str = ""


def retry_after_seconds(value: str, now: float | None = None) -> float:
    """Retry-After（秒または HTTP 日付）→ 待つ秒数。読めなければ 1 時間。上限 24 時間。"""
    value = (value or "").strip()
    try:
        seconds = float(value) if value.replace(".", "", 1).isdigit() else parsedate_to_datetime(value).timestamp() - (now or time.time())
    except (TypeError, ValueError, IndexError):
        seconds = 3600.0
    return max(60.0, min(seconds, 86400.0))


def crawl_delay(text: str, agent: str = AGENT) -> float:
    """robots.txt の Crawl-delay（自分の名前のグループ → `*`）。Protego が無いときの最小の読み取り。"""
    me, found, group, agents, reading = agent.casefold(), {}, [], [], False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (x.strip() for x in line.split(":", 1))
        key = key.casefold()
        if key == "user-agent":
            if not reading:
                agents = []
            agents.append(value.casefold())
            reading = True
        else:
            reading = False
            if key == "crawl-delay":
                try:
                    delay = float(value)
                except ValueError:
                    continue
                for name in agents:
                    if name == "*" or name in me:
                        found[name] = delay
    specific = [v for k, v in found.items() if k != "*"]
    return max(0.0, (specific[0] if specific else found.get("*", 0.0)))


async def builtin_parser(text: str, url: str) -> tuple[bool, float]:
    from urllib.parse import urlsplit

    p = urlsplit(url)
    return robots.allowed(text, (p.path or "/") + (f"?{p.query}" if p.query else "")), crawl_delay(text)


async def protego_parser(text: str, url: str) -> tuple[bool, float]:
    """専用 web-robots venv の Protego（子プロセス・資源の上限つき）。導入されていなければ StopCrawl("robots_denied")。"""
    from app.features import registry

    python = await asyncio.to_thread(lambda: registry._feature_root("web-robots") / "venv" / "bin" / "python")
    if not await asyncio.to_thread(python.is_file):
        raise FileNotFoundError("web-robots")
    proc = await asyncio.create_subprocess_exec(
        str(python), "-I", str(WORKER), *(["--watched"] if host.memory_needs_watch else []), stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    watch = asyncio.create_task(watch_memory(proc, 256 * 1024 * 1024))
    try:
        raw, _ = await asyncio.wait_for(proc.communicate(json.dumps({"text": text, "url": url}).encode()), 4)
        if proc.returncode != 0 or len(raw) > 1024:
            raise StopCrawl("robots_denied")
        result = json.loads(raw)
        if type(result["allowed"]) is not bool:
            raise ValueError("invalid robots verdict")
        delay = float(result["delay"])
        if not math.isfinite(delay) or delay < 0:
            raise ValueError("invalid crawl-delay")
        return result["allowed"], delay
    except (OSError, ValueError, KeyError, TypeError, TimeoutError) as exc:
        raise StopCrawl("robots_denied") from exc
    finally:
        watch.cancel()
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def parse_robots(text: str, url: str) -> tuple[bool, float]:
    """Protego があればそれ、導入されていなければ既存の最小の解析（どちらも通信しない）。"""
    try:
        return await protego_parser(text, url)
    except FileNotFoundError:
        return await builtin_parser(text, url)


class CrawlTransport:
    def __init__(self, root: str, *, policy: egress.Policy | None = None, parser: Parser = parse_robots,
                 interval: float = 2.0, requests: int = 0, bytes_: int = 0, elapsed: float = 0.0):
        self.policy = policy or egress.DEFAULT_POLICY
        self.ports = frozenset(self.policy.ports)
        self.root, _ = crawl._url(root, self.ports)
        self.parser = parser
        self.deadline = time.monotonic() + max(0.0, MAX_SECONDS - elapsed)
        self.started = time.monotonic()
        self.elapsed0 = elapsed
        self.bytes = bytes_
        self.requests = requests
        self.interval = max(1.0, min(float(interval), MAX_DELAY))
        self.delay = self.interval
        self.last = 0.0
        self.stopped = False
        self.retry_after = 0.0           # 429/503 の Retry-After（秒）。呼び出し側が再開してよい時刻に直す
        self.sitemaps: list[str] = []    # robots.txt の Sitemap 行（同一 origin だけ）
        self._robots: str | None = None
        self._lock = asyncio.Lock()

    @property
    def elapsed(self) -> float:
        return self.elapsed0 + (time.monotonic() - self.started)

    def _target(self, parent: str, url: str) -> str:
        target = crawl.scoped_url(self.root, parent, url, self.ports)
        if target is None:
            raise StopCrawl("security_rejected")
        return target

    def _remaining(self) -> float:
        remaining = self.deadline - time.monotonic()
        if self.stopped:
            raise StopCrawl("blocked")
        if remaining <= 0 or self.requests >= MAX_REQUESTS:
            raise StopCrawl("budget_exhausted")
        return remaining

    async def _request(self, client: httpx.AsyncClient, url: str, cap: int) -> Response:
        ensure_external_allowed("Web 巡回")
        wait = max(0.0, self.last + self.delay - time.monotonic())
        if wait >= self._remaining():
            raise StopCrawl("budget_exhausted")
        await _sleep(wait)
        self.requests += 1
        self.last = time.monotonic()
        async with client.stream("GET", url) as r:
            if r.status_code in (429, 503) or r.headers.get("retry-after"):
                # 待って再試行しない。crawl 全体を止め、呼び出し側が再開してよい時刻を DB に残す
                self.stopped = True
                self.retry_after = retry_after_seconds(r.headers.get("retry-after", ""))
                raise StopCrawl("blocked")
            if r.status_code in (301, 302, 303, 307, 308):
                return Response(url, r.status_code, "", b"", r.headers.get("location", ""))
            if r.status_code != 200:
                return Response(url, r.status_code, "", b"")
            if r.headers.get("content-encoding", "identity").casefold() != "identity":
                raise StopCrawl("unsupported")
            limit = min(cap, MAX_TOTAL - self.bytes)
            if limit <= 0:
                raise StopCrawl("budget_exhausted")
            raw_length = r.headers.get("content-length")
            if raw_length is not None and (not raw_length.isdecimal() or int(raw_length) > limit):
                raise StopCrawl("too_large")
            data = bytearray()
            async for chunk in r.aiter_bytes(chunk_size=64 * 1024):
                self.bytes += len(chunk)
                if len(data) + len(chunk) > limit or self.bytes > MAX_TOTAL:
                    raise StopCrawl("too_large")
                data.extend(chunk)
            return Response(url, 200, r.headers.get("content-type", ""), bytes(data))

    async def _load_robots(self, client: httpx.AsyncClient) -> str:
        target = self._target(self.root, "/robots.txt")
        for _ in range(MAX_REDIRECTS + 1):
            r = await self._request(client, target, MAX_ROBOTS)
            if r.status in (301, 302, 303, 307, 308):
                target = self._target(target, r.location)
                continue
            if r.status in (404, 410):
                return ""
            if r.status == 200:
                text = r.body.decode("utf-8-sig", errors="strict")
                for m in re.finditer(r"(?im)^\s*sitemap\s*:\s*(\S+)", text):
                    url = crawl.scoped_url(self.root, self.root, m.group(1), self.ports)
                    if url and url not in self.sitemaps and len(self.sitemaps) < 5:
                        self.sitemaps.append(url)
                return text
            break
        raise StopCrawl("robots_denied")

    async def get(self, url: str) -> Response:
        """1 URL の取得。停止・拒否は StopCrawl（status つき）。自動再試行なし。"""
        ensure_external_allowed("Web 巡回")
        target = self._target(self.root, url)
        async with self._lock:
            try:
                async with asyncio.timeout(min(self._remaining(), self.delay + 45)):
                    async with egress.guarded_client(timeout=15, policy=self.policy,
                                                     headers={"User-Agent": AGENT, "Accept-Encoding": "identity"}) as client:
                        if self._robots is None:
                            self._robots = await self._load_robots(client)
                        for _ in range(MAX_REDIRECTS + 1):
                            allowed, delay = await self.parser(self._robots, target)
                            if not allowed or not math.isfinite(delay) or delay < 0 or delay > MAX_DELAY:
                                raise StopCrawl("robots_denied")
                            self.delay = max(self.interval, delay)
                            response = await self._request(client, target, MAX_BODY)
                            if response.status in (301, 302, 303, 307, 308):
                                target = self._target(target, response.location)
                                continue
                            if response.status in (401, 403):
                                raise StopCrawl("blocked")
                            if response.status == 200 and "html" in response.content_type.casefold() and len(response.body) < 60_000:
                                from app.web_collector import fetch
                                body = fetch._decode(response.body, response.content_type)
                                if fetch.is_challenge(body, fetch.visible_text(body)):
                                    self.stopped = True
                                    self.retry_after = 3600.0
                                    raise StopCrawl("captcha")
                            return response
                        raise StopCrawl("http_error")
            except (egress.EgressRejected, ExternalResearchBlocked) as exc:
                raise StopCrawl("security_rejected") from exc
            except UnicodeError as exc:
                raise StopCrawl("robots_denied") from exc
            except (TimeoutError, httpx.TimeoutException) as exc:
                raise StopCrawl("timeout") from exc
            except (httpx.HTTPError, OSError) as exc:
                raise StopCrawl("http_error") from exc
