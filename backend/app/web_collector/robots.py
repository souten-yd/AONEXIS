"""そのページを機械で取ってよいか（robots.txt・ページの印・サイトごとの設定）。判定はここの 1 か所だけ。

使う所: サイトの巡回（crawl_http）・ニュースの一覧の巡回（news/probe）・ブラウザへ進むとき（fetch）・PDF と公報と公開規格の取得。

- robots.txt は RFC 9309: 名前の当たるグループは **全部まとめて** 1 つの規則にする・最長一致（同じ長さなら Allow）・`*` と `$`・
  %エンコードをそろえてから比べる・リダイレクトは 5 回まで・512 KiB まで読む。
- 決まりのほかに読むもの: Crawl-delay・Request-rate（間隔）、Content-Signal の `ai-input=no`（AI に読ませることを断る印。集めた物は
  Knowledge で AI が読むので、断りとして扱う）。
- robots.txt が無い（4xx）なら制限なし。401/403/429・5xx・通信の失敗は「確かめられない」＝**取らない**。
- 断られたページは既定で取らない。サイトごとの設定（site_policy）で変えられる: allow＝断っていても取る（間隔は 10 秒以上）、
  deny＝いつも取らない。ログイン・403・ロボット確認は、設定にかかわらず取りに行く側が止まる（ここでは扱わない）。
"""
from __future__ import annotations

import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Awaitable, Callable
from urllib.parse import quote, urlsplit

from app.security.offline import ExternalResearchBlocked
from app.web_collector import egress, site_policy

AGENT = "ControlDeck-WebCollector"
TTL_S = 3600
RETRY_S = 300            # 確かめられなかったときは、早めにもう一度見る
MAX_BYTES = 512 * 1024
MAX_REDIRECTS = 5
MAX_DELAY_S = 30.0       # これより長い間隔を求めるサイトは、既定では巡回しない
FORCED_DELAY_S = 10.0    # 断っているサイトを設定で許したときの間隔の下限
MAX_CACHED = 500

Get = Callable[[str], Awaitable[tuple[int, dict, bytes]]]


@dataclass(frozen=True)
class Rules:
    rules: tuple[tuple[bool, tuple[str, ...], bool, int], ...] = ()     # (Allow か, `*` で分けた並び, `$` で終わるか, 長さ)
    delay: float = 0.0
    ai_input: bool = True
    sitemaps: tuple[str, ...] = ()

    def allows(self, path: str) -> bool:
        path = _normal(path)
        if path == "/robots.txt":
            return True
        verdict, best = True, -1
        for allow, parts, ends, size in self.rules:
            if (size > best or (size == best and allow)) and _matches(parts, ends, path):
                verdict, best = allow, size
        return verdict


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    robots: str              # allowed / denied / unknown（robots.txt の側の答え。設定で許しても変わらない）
    reason: str = ""         # 断られている理由（設定で許したときも残す）
    delay: float = 0.0       # 求められている間隔（秒）
    mode: str = "default"    # サイトごとの設定（default / allow / deny）
    sitemaps: tuple[str, ...] = ()
    fetched: bool = False    # いま robots.txt を取りに行ったか（要求の数・間隔に数える）


def _normal(path: str) -> str:
    """比べる前に、%エンコードの書き方をそろえる（RFC 9309 §2.2.2）。"""
    def one(m: re.Match) -> str:
        char = chr(int(m.group(1), 16))
        return char if char.isascii() and (char.isalnum() or char in "-._~") else m.group(0).upper()

    return quote(re.sub(r"%([0-9A-Fa-f]{2})", one, path), safe="/?:@!$&'()*+,;=%[]|~")


def _matches(parts: tuple[str, ...], ends: bool, path: str) -> bool:
    """`*` を含む規則の一致。正規表現にしない（相手の書いた規則で遅くならないように、前から順に探すだけ）。"""
    if not path.startswith(parts[0]):
        return False
    at = len(parts[0])
    if len(parts) == 1:
        return not ends or at == len(path)
    for part in parts[1:-1]:
        found = path.find(part, at)
        if found < 0:
            return False
        at = found + len(part)
    if ends:
        return path.endswith(parts[-1]) and len(path) - len(parts[-1]) >= at
    return path.find(parts[-1], at) >= 0


def _seconds(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError:
        return 0.0
    return seconds if 0 <= seconds < 1e6 else 0.0


def _rate(value: str) -> float:
    """Request-rate の `1/5s`・`1/2m`（回数 / 時間）→ 1 回あたりの秒。"""
    m = re.fullmatch(r"(\d{1,6})\s*/\s*(\d{1,6})\s*([smh]?)(?:\s.*)?", value.strip().lower())
    return int(m[2]) * {"m": 60, "h": 3600}.get(m[3], 1) / int(m[1]) if m and int(m[1]) else 0.0


def parse(text: str, agent: str = AGENT) -> Rules:
    me = agent.casefold()
    names: list[str] = []
    reading, best = False, -1
    rules: list[tuple[bool, tuple[str, ...], bool, int]] = []
    delay, ai_input, sitemaps = 0.0, True, []
    for raw in text.splitlines():
        key, sep, value = raw.split("#", 1)[0].partition(":")
        key, value = key.strip().casefold(), value.strip()
        if not sep:
            continue
        if key == "user-agent":
            names = [*names, value.casefold()] if reading else [value.casefold()]
            reading = True
            continue
        if key == "sitemap":             # グループに属さない（途中にあってもグループを切らない）
            if value and len(sitemaps) < 20:
                sitemaps.append(value)
            continue
        if key not in ("allow", "disallow", "crawl-delay", "request-rate", "content-signal"):
            continue
        reading = False
        size = max((0 if n == "*" else len(token) for n in names
                    if n == "*" or ((token := re.match(r"[a-z0-9_\-]*", n)[0]) and me.startswith(token))), default=-1)
        if size < 0 or size < best:
            continue
        if size > best:                  # もっと長い名前で当たった: それまでの（`*` などの）規則は使わない
            best, rules, delay, ai_input = size, [], 0.0, True
        if key == "crawl-delay":
            delay = max(delay, _seconds(value))
        elif key == "request-rate":
            delay = max(delay, _rate(value))
        elif key == "content-signal":
            ai_input = ai_input and not re.search(r"\bai-input\s*=\s*no\b", value, re.I)
        elif value:                      # 空の Disallow は何も禁じない
            ends = value.endswith("$")
            pattern = _normal(value[:-1] if ends else value)
            if not pattern.startswith(("/", "*")):
                pattern = "/" + pattern
            rules.append((key == "allow", tuple(re.sub(r"\*+", "*", pattern).split("*")), ends, len(pattern) + ends))
    return Rules(tuple(rules), delay, ai_input, tuple(sitemaps))


def allowed(text: str, path: str, agent: str = AGENT) -> bool:
    """robots.txt の本文に対して、path（クエリ付き）を取得してよいか。"""
    return parse(text, agent).allows(path)


# (origin, 名前) → (使ってよい時刻の終わり, 規則 か None＝確かめられない, 理由)
_cache: OrderedDict[tuple[str, str], tuple[float, Rules | None, str]] = OrderedDict()


async def _guarded_get(url: str, policy: egress.Policy, timeout: float, agent: str) -> tuple[int, dict, bytes]:
    """関所を通して取る（robots.txt のリダイレクトは 5 段まで。各段は検査される）。"""
    async with egress.guarded_client(timeout=timeout, policy=policy, headers={"User-Agent": agent}) as client:
        for _ in range(MAX_REDIRECTS + 1):
            async with client.stream("GET", url) as response:
                nxt = egress.redirect_target(url, response)
                if nxt is not None:
                    url = nxt
                    continue
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_BYTES:
                        break
                return response.status_code, dict(response.headers), bytes(body[:MAX_BYTES])
    return 404, {}, b""          # 追い切れないときは「無い」と同じ（RFC 9309 §2.3.1.2）


async def _load(origin: str, agent: str, get: Get) -> tuple[Rules | None, str]:
    try:
        status, _headers, body = await get(f"{origin}/robots.txt")
    except ExternalResearchBlocked:      # 秘密の会話など（相手の答えではないので覚えない）
        raise
    except Exception:  # noqa: BLE001 - 取得できなければ確かめられない
        return None, "robots.txt を確かめられませんでした（つながりません）"
    if status in (401, 403, 429) or status >= 500:
        return None, f"robots.txt を確かめられませんでした（HTTP {status}）"
    return parse(body.decode("utf-8-sig", errors="replace") if status < 300 else "", agent), ""


async def verdict(url: str, *, policy: egress.Policy | None = None, timeout: float = 10, agent: str = AGENT,
                  get: Get | None = None) -> Verdict:
    """この URL を取ってよいか。robots.txt は origin ごとに 1 時間覚える。"""
    parts = urlsplit(url)
    mode = await site_policy.amode(parts.hostname or "")
    if mode == "deny":
        return Verdict(False, "unknown", "このサイトは「巡回しない」に設定しています", mode=mode)
    origin = f"{parts.scheme}://{parts.netloc}"
    key, fetched = (origin, agent), False
    hit = _cache.get(key)
    if hit is None or time.monotonic() >= hit[0]:
        async def guarded(target: str) -> tuple[int, dict, bytes]:
            return await _guarded_get(target, policy or egress.DEFAULT_POLICY, timeout, agent)

        try:
            rules, why = await _load(origin, agent, get or guarded)
        except ExternalResearchBlocked as exc:
            return Verdict(False, "unknown", str(exc), mode=mode)
        hit = _cache[key] = (time.monotonic() + (TTL_S if rules is not None else RETRY_S), rules, why)
        fetched = True
        while len(_cache) > MAX_CACHED:
            _cache.popitem(last=False)
    _, rules, why = hit
    if rules is None:
        return Verdict(mode == "allow", "unknown", why, FORCED_DELAY_S if mode == "allow" else 0.0, mode, fetched=fetched)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    if not rules.allows(path):
        why = f"robots.txt が {(parts.path or '/')[:200]} の取得を断っています"
    elif not rules.ai_input:
        why = "robots.txt が、AI に読ませることを断っています（Content-Signal: ai-input=no）"
    elif rules.delay > MAX_DELAY_S:
        why = f"robots.txt が {rules.delay:g} 秒おきの取得を求めています（長すぎるので巡回しません）"
    if not why:
        return Verdict(True, "allowed", "", rules.delay, mode, rules.sitemaps, fetched)
    delay = min(max(rules.delay, FORCED_DELAY_S), MAX_DELAY_S) if mode == "allow" else rules.delay
    return Verdict(mode == "allow", "denied", why, delay, mode, rules.sitemaps, fetched)


async def check(url: str, **options) -> tuple[bool, str]:
    """(取得してよいか, 理由)。理由は断られたときだけ。"""
    v = await verdict(url, **options)
    return v.allowed, "" if v.allowed else v.reason


def forget() -> None:
    """覚えている robots.txt を捨てる。"""
    _cache.clear()


_META = re.compile(r"<meta\b[^<>]{0,600}>", re.I)
_WITH_VALUE = {"unavailable_after", "max-snippet", "max-image-preview", "max-video-preview"}


def page_marks(headers: list[str], html: str = "", agent: str = AGENT) -> set[str]:
    """ページ自身の断りの印 {"noindex", "nofollow"}（X-Robots-Tag の見出しと <meta name="robots">）。none は両方。
    bot の名前が付いた印は、自分の名前のものだけを見る。"""
    me, found = agent.casefold(), []
    for line in headers:
        name, sep, rest = line.casefold().partition(":")
        if sep and name.strip() not in _WITH_VALUE and re.fullmatch(r"\s*[a-z0-9_\-]+\s*", name):
            if not me.startswith(name.strip()):
                continue
            line = rest
        found.append(line)
    for tag in _META.findall(html[:200_000]):
        name = re.search(r"""\bname\s*=\s*["']?([\w\-]+)""", tag, re.I)
        content = re.search(r"""\bcontent\s*=\s*["']?([^"'<>]+)""", tag, re.I)
        if name and content and name[1].casefold() in ("robots", me):
            found.append(content[1])
    marks = {m.strip() for line in found for m in line.casefold().split(",")}
    return {"noindex", "nofollow"} if "none" in marks else marks & {"noindex", "nofollow"}
