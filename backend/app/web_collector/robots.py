"""そのサイトを機械で取ってよいか（robots.txt・ページの印・設定）の判定。どの道もここを 1 回通る。入口は 2 つ:
- `check`: ページを読む・ファイルを保存する・ブラウザで開く前（1 ページずつ）
- `verdict`: 巡回（たくさんのページを続けて取る。crawl_http・news/probe）の前。robots.txt の間隔と、AI に読ませることへの断りも見る
設定も 2 つで、効く順は サイトごとの設定（site_policy） → `read_disallowed`:
- サイトごと: 「いつも取らない」は読むのも巡回も止める。「許す」はそのサイトだけ、断っていても取る（巡回は 10 秒以上の間隔）。移動の先は、
  移動の先のサイトの設定で見る（最初のサイトの許しを引き継がない）
- `read_disallowed`（全部のサイト）は `check` だけに効く。**巡回はこの設定では変わらない**（変えられるのはサイトごとの設定だけ）

- 既定では、サイトが機械での読み取りを断っている（robots.txt の Disallow）ページを読まない。設定「機械での読み取りを断っているサイトも読む」
  （`read_disallowed`。既定 切）を入にすると、robots.txt を見ずに通す。**ログイン・401/403/429・ロボット確認・内部アドレスの遮断・秘密の会話は
  別の検査で、この設定では何も変わらない**。
- `check` の対象は**ページの本文とファイルの保存**（ブラウザで開くページと、その中の iframe・ニュースの記事のページを含む）。リダイレクトや
  JavaScript の移動の先も、取りに行く前に 1 回ずつ見る。
- 対象外: 画像の表示（一覧の小さな画像・答えに添える画像）と、ページの部品（画像・スクリプト・ページの JavaScript が自分で読む通信〔fetch・XHR〕・
  先読み〔prefetch〕。どれもブラウザが閲覧者として行う通信）、公式の API（GitHub・OpenAlex など）、
  RSS と検索エンジン（機械が読むための入口）、ニュースの「サイトを追加」で入れた URL を 1 回だけ見る下見（断っていることは画面で伝える）、Workflow の http.request（利用者が書いた要求そのもの）、管理者が許した LAN の機器。
- Google の仕様に沿う最小の実装: User-agent のグループ選択（自分の名前 → `*`。同じ名前の組は合わせる）、最長一致の規則（同じ長さなら Allow）、
  `*` と `$`。組の区切りと綴り違い（Useragent・Dissallow・コロン無し）の読み方は Protego に合わせる。path は実際に送る形にそろえてから比べる。robots.txt が 4xx なら制限なし、429・5xx・時間切れは**拒否扱い**（確かめられないものは
  進まない）。サイトにつながらない・証明書を確かめられないときは httpx.ConnectError（断られたのではないので、設定の案内を付けない）。
- 取得は egress（検査済みの IP）。結果は origin ごとに覚える（読めたら 1 時間、確かめられなかったら 1 分だけ）。
  同じ origin への同時の問い合わせは 1 回にまとめる（調査は同じサイトを何ページも並べて読む）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import string
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from app.security.offline import ExternalResearchBlocked, ensure_external_allowed
from app.web_collector import egress, site_policy

logger = logging.getLogger("control_deck.web_collector.robots")

AGENT = "ControlDeck-WebCollector"
TIMEOUT_S = 5            # 1 サイトを確かめる時間（リダイレクトを含む）。ページを読む前の待ちなので短くする
TTL_S = 3600
RETRY_S = 60             # 確かめられなかった（429・5xx・通信の失敗）ことを覚える時間。一時的な不調を長く引きずらない
MAX_BYTES = 500_000      # これより後ろは読まない（Google の上限と同じ）
REDIRECTS = 5            # robots.txt のリダイレクトを追う段数（Google と同じ。各段は検査される）
MAX_DELAY_S = 30.0       # これより長い間隔を求めるサイトは、既定では巡回しない
FORCED_DELAY_S = 10.0    # 断っているサイトを設定で許して巡回するときの、間隔の下限
_CACHE_MAX = 300         # 覚える origin の数
_Hit = tuple[float, str | None, str, int]
_cache: dict[str, _Hit] = {}                           # origin → (取得時刻, 本文 None=確かめられない, つながらない理由, HTTP の状態)
_asking: dict[tuple, asyncio.Task] = {}                # 問い合わせ中（(event loop, origin, 方針) → task）

# 断った理由に添える、利用者への案内（チャット・Workflow・調査・保存が同じ文を出す）
HOW_TO_ALLOW = ("管理者が、設定の「機械での読み取りを断っているサイトも読む」（AI › 機能ごとの AI › 調査）を入にするか、"
                "Knowledge の「Web から集める」でこのサイトを許すと読めます")
SITE_CLOSED = "設定で「いつも取らない」にしたサイトです（Knowledge の「Web から集める」で変えられます）"


class RobotsDenied(Exception):
    """robots.txt の関所で止まった。文はそのまま利用者へ見せられる（理由と、設定で変えられること）。"""


def _settings_path() -> Path:
    from app.config import data_dir

    return data_dir() / "web_collector" / "settings.json"


def read_disallowed() -> bool:
    """robots.txt が断っているサイトも読む設定か。無い・壊れている・true 以外の値は切。"""
    try:
        return json.loads(_settings_path().read_text(encoding="utf-8"))["read_disallowed"] is True
    except FileNotFoundError:
        return False
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("Web 収集の設定を読めないため、切として扱います")
        return False


def set_read_disallowed(on: bool) -> None:
    from app.jsonfile import write_json

    write_json(_settings_path(), {"read_disallowed": on is True}, make_parents=True)


_LITERAL = "".join(c for c in string.printable if c not in string.whitespace + '"<>`{}')
_SAME = frozenset(_LITERAL) - set("/?#%*$&")        # %XX で書いても同じ意味の文字（残りは、区切りや規則の印として意味が変わる）


def _norm(text: str) -> str:
    """文字の書き方をそろえる: 日本語などは %XX へ、%XX で書いても同じ文字は元の文字へ、16 進は大文字へ（%70rivate と private・%3A と「:」・%e8 と %E8 は同じ）。"""
    return re.sub(r"%([0-9A-Fa-f]{2})", lambda m: c if (c := chr(int(m[1], 16))) in _SAME else m[0].upper(), quote(text, safe=_LITERAL))


def path_of(url: str) -> str:
    """その URL で実際に送る path（クエリ付き）。形が正しくなければ httpx.InvalidURL。"""
    return httpx.URL(url).raw_path.decode("ascii")


def _matches(pattern: str, path: str) -> bool:
    """`*`（任意の文字）と末尾の `$`（終わり）の一致。相手の書いた規則なので、正規表現にせず左から順に探す（`*` を並べて計算を爆発させない）。"""
    end = pattern.endswith("$")
    first, *rest = (pattern[:-1] if end else pattern).split("*")
    if not path.startswith(first):
        return False
    at = len(first)
    if not rest:
        return at == len(path) or not end
    for piece in rest[:-1] if end else rest:
        found = path.find(piece, at)
        if found < 0:
            return False
        at = found + len(piece)
    return not end or (path.endswith(rest[-1]) and len(path) - len(rest[-1]) >= at)


_FIELD = re.compile(r"(?:(user[- ]?agent)|(dis{1,2}al{1,2}ow|diasllow|disallaw)|(allow)|(crawl[- ]delay)|(request[- ]rate)|(visit[- ]time))(?:\s*:|\s)\s*(.*)", re.I)
SITE_WIDE = frozenset({"sitemap", "sitemaps", "site-map", "host"})       # サイト全体の項目。組を区切らない


def fields(text: str) -> Iterator[tuple[str, str]]:
    """robots.txt の行を (項目, 値) で。よくある綴り違いとコロンの無い行は正しい名前に直す。知らない項目も、組を区切るので返す。"""
    for raw in text.removeprefix("\ufeff").splitlines():
        line = raw.split("#", 1)[0].strip()
        if match := _FIELD.fullmatch(line):
            yield next(key for key, hit in zip(("user-agent", "disallow", "allow", "crawl-delay", "request-rate", "visit-time"), match.groups()) if hit), match[7]
        elif ":" in line:
            key, value = line.split(":", 1)
            yield key.strip().casefold(), value.strip()


def product(value: str) -> str:
    """User-agent の行の名前（`ControlDeck-WebCollector/1.0` のような版や説明と、名前の後ろの `*` は除く）。"""
    name = re.split(r"[/\s]", value.casefold(), maxsplit=1)[0]
    return name.replace("*", "") or name


def _mine(text: str, agent: str) -> list[tuple[str, str]]:
    """自分に当たる組の行（項目, 値）。自分の名前に当たる組（最も長い一致）を優先、無ければ *。同じ名前の組が分かれて書いてあれば、合わせて 1 つの組として見る。"""
    groups: list[tuple[list[str], list[tuple[str, str]]]] = []
    agents: list[str] = []
    rules: list[tuple[str, str]] = []
    reading_agents = False
    for key, value in fields(text):
        if key == "user-agent":
            if not reading_agents and (agents or rules):
                groups.append((agents, rules))
                agents, rules = [], []
            agents.append(product(value))
            reading_agents = True
        elif key not in SITE_WIDE:
            reading_agents = False
            if value or key in {"crawl-delay", "request-rate", "visit-time"}:  # 空の Disallow は何も禁じない。時刻・間隔は空でも検査する
                rules.append((key, value))
    if agents or rules:
        groups.append((agents, rules))
    me = agent.casefold()
    mine = max((name for names, _ in groups for name in names if name and name in me), key=len, default="*")
    return [rule for names, group in groups if mine in names for rule in group]


def _allows(rules: list[tuple[str, str]], path: str) -> bool:
    path = _norm(path_of("http://h" + _norm(path)))        # %2e で書いた .. を戻してから、もう一度まとめる
    if path == "/robots.txt":            # 断りの書いてあるファイルそのものは、いつでも読んでよい（RFC 9309 §2.2.2）
        return True
    verdict, length = True, -1
    for key, pattern in rules:
        if key not in ("allow", "disallow"):
            continue
        pattern = _norm(pattern)         # 規則の . は「/.（隠しファイル）」のような書き始めなので、まとめない
        if _matches(pattern, path) and (len(pattern) > length or (len(pattern) == length and key == "allow")):
            verdict, length = key == "allow", len(pattern)
    return verdict


def allowed(text: str, path: str, agent: str = AGENT) -> bool:
    """robots.txt の本文に対して、path（クエリ付き）を取得してよいか。"""
    return _allows(_mine(text, agent), path)


def _delay(key: str, value: str) -> float | None:
    """求められている間隔（秒）。非標準の時間制約を安全に読めないときは None。無関係な項目は 0。"""
    if key == "visit-time":
        return None  # 時間帯に従った巡回は未対応。無制限と解釈しない。
    if key == "request-rate":
        m = re.fullmatch(r"(\d{1,6})\s*/\s*(\d{1,6})\s*([smh]?)", value.lower())
        return int(m[2]) * {"m": 60, "h": 3600}.get(m[3], 1) / int(m[1]) if m and int(m[1]) and int(m[2]) else None
    if key != "crawl-delay":
        return 0.0
    return float(value) if re.fullmatch(r"\d{1,6}(?:\.\d{1,6})?", value) else None


def _known(origin: str) -> _Hit | None:
    hit = _cache.get(origin)
    if hit is None or time.monotonic() - hit[0] > (RETRY_S if hit[1] is None else TTL_S):
        return None
    return hit


async def _ask(origin: str, policy: egress.Policy, timeout: float) -> _Hit:
    """robots.txt を取って覚える。最初の宛先が内部のアドレスなら EgressRejected（ページの取得と同じ扱いにするため、ここで丸めない）。"""
    body, down, url, status = None, "", f"{origin}/robots.txt", 0
    try:
        async with asyncio.timeout(timeout), egress.guarded_client(timeout=timeout, policy=policy, headers={"User-Agent": AGENT}) as client:
            for hop in range(REDIRECTS + 1):
                try:
                    async with client.stream("GET", url) as response:
                        nxt = egress.redirect_target(url, response)
                        if nxt is not None:
                            url = nxt
                            continue
                        status, got = response.status_code, bytearray()
                        if status < 400:
                            async for chunk in response.aiter_bytes():
                                got += chunk
                                if len(got) >= MAX_BYTES:
                                    break
                        body = None if status >= 500 or status == 429 else bytes(got[:MAX_BYTES]).decode("utf-8-sig", errors="replace")
                        break
                except egress.EgressRejected:
                    if hop == 0:
                        raise
                    break       # robots.txt の移動先が内部のアドレス。確かめられない
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, OSError, ValueError) as exc:
        logger.info("robots.txt を確かめられません: %s（%s）", origin, type(exc).__name__)
        body, down = None, egress.down_reason(url, exc) if isinstance(exc, httpx.ConnectError) and url == f"{origin}/robots.txt" else ""
    hit = (time.monotonic(), body, down, status)
    _cache.pop(origin, None)
    _cache[origin] = hit
    while len(_cache) > _CACHE_MAX:
        _cache.pop(next(iter(_cache)))
    return hit


def _asked(key: tuple):
    def done(task: asyncio.Task) -> None:
        if _asking.get(key) is task:
            del _asking[key]
        if not task.cancelled():
            task.exception()        # 待つ人が全員いなくなっていても、失敗を読んだことにする
    return done


async def _look(origin: str, policy: egress.Policy, timeout: float) -> _Hit:
    """覚えていればそれ、無ければ問い合わせる。同じサイトを聞いている人がいれば、その答えを一緒に待つ。"""
    while True:
        ensure_external_allowed("robots.txt の確認")     # 秘密の会話は、覚えていても・人の問い合わせに乗るだけでも進まない
        if (hit := _known(origin)) is not None:
            return hit
        key = (asyncio.get_running_loop(), origin, id(policy))
        task = _asking.get(key)
        mine = task is None or task.done()
        if mine:
            task = _asking[key] = asyncio.create_task(_ask(origin, policy, timeout))
            task.add_done_callback(_asked(key))
        try:
            return await asyncio.shield(task)            # 待つのをやめた人がいても、ほかの人の問い合わせは続ける
        except ExternalResearchBlocked:
            if mine:
                raise
            # 聞いていた人の会話が途中で秘密になった。自分の許可を確かめ直して、自分で聞く


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2].lower()}"


async def check(url: str, *, policy: egress.Policy | None = None, timeout: float = TIMEOUT_S, agent: str = AGENT) -> tuple[bool, str]:
    """(進んでよいか, 理由)。理由は断るときだけで、そのまま利用者へ見せられる文。agent は、相手に名乗る名前。
    秘密の会話は、設定に関係なく ExternalResearchBlocked。内部のアドレスは EgressRejected（設定が入のときはここでは見に行かないので、
    続く取得が通る同じ検査〔egress〕で止まる）。サイトにつながらなければ httpx.ConnectError（続く取得の失敗と同じ扱いになる）。"""
    ensure_external_allowed("robots.txt の確認")
    policy = policy or egress.DEFAULT_POLICY
    parts = urlsplit(url)
    host = parts.hostname or ""
    mode = await site_policy.amode(host)
    if mode == "deny":
        return False, f"{host} は、{SITE_CLOSED}"
    if policy.allow_hosts or policy.allow_networks:      # 管理者が許した LAN の機器（NAS・ルーター）は、断っている外のサイトではない
        port = parts.port or (443 if parts.scheme == "https" else 80)
        if all(egress._is_lan(a) for a in await egress.resolve_public(host, port, policy)):  # noqa: SLF001
            return True, ""
    if mode == "allow" or await asyncio.to_thread(read_disallowed):
        return True, ""
    _, body, down, _ = await _look(_origin(url), policy, timeout)
    if down:
        raise httpx.ConnectError(down)
    if body is None:
        return False, f"{host} の robots.txt を確かめられませんでした（サイトの一時的な不調など）。確かめられないサイトは読みません。少し待ってから試してください。{HOW_TO_ALLOW}"
    if allowed(body, path_of(url), agent):
        return True, ""
    return False, f"{host} は、このページの機械での読み取りを断っています（robots.txt）。{HOW_TO_ALLOW}"


@dataclass(frozen=True)
class Verdict:
    """巡回してよいか。"""
    allowed: bool
    robots: str              # allowed / denied / unknown（robots.txt の側の答え。設定で許しても変わらない）
    reason: str = ""         # 断られている理由（設定で許したときも残す）
    delay: float = 0.0       # 求められている間隔（秒）
    mode: str = "default"    # サイトごとの設定（default / allow / deny）
    sitemaps: tuple[str, ...] = ()
    fetched: bool = False    # いま robots.txt を取りに行ったか（要求の数・間隔に数える）


async def verdict(url: str, *, policy: egress.Policy | None = None, timeout: float = 10, agent: str = AGENT) -> Verdict:
    """この URL を巡回で取ってよいか。1 ページずつ読む `check` より厳しく見る:
    robots.txt そのものを 401/403 で断るサイト・AI に読ませることを断る印（Content-Signal: ai-input=no。集めた物は AI が読む）・長すぎる間隔も断りとして扱う。
    秘密の会話は ExternalResearchBlocked。内部のアドレスは、設定で許していても断る。"""
    ensure_external_allowed("Web 巡回")
    host, origin = urlsplit(url).hostname or "", _origin(url)
    mode = await site_policy.amode(host)
    if mode == "deny":
        return Verdict(False, "unknown", SITE_CLOSED, mode=mode)
    fetched, may = _known(origin) is None, mode == "allow"
    try:
        _, body, down, status = await _look(origin, policy or egress.DEFAULT_POLICY, timeout)
    except egress.EgressRejected as exc:
        return Verdict(False, "unknown", str(exc), mode=mode, fetched=fetched)
    if body is None or status in (401, 403):
        why = down or f"robots.txt を確かめられませんでした（{f'HTTP {status}' if status else 'つながりません'}）"
        return Verdict(may, "unknown", why, FORCED_DELAY_S if may else 0.0, mode, fetched=fetched)
    rules = _mine(body, agent)
    timing = [(k, _delay(k, v)) for k, v in rules]
    delay = max((d for _, d in timing if d is not None), default=0.0)
    unknown_timing = next((k for k, d in timing if d is None), None)
    sitemaps = tuple(v for k, v in fields(body) if k in ("sitemap", "sitemaps", "site-map") and v)[:20]
    why = ""
    if not _allows(rules, path_of(url)):
        why = f"robots.txt が {(urlsplit(url).path or '/')[:200]} の取得を断っています"
    elif any(k == "content-signal" and re.search(r"\bai-input\s*=\s*no\b", v, re.I) for k, v in rules):
        why = "robots.txt が、AI に読ませることを断っています（Content-Signal: ai-input=no）"
    elif unknown_timing is not None:
        why = f"robots.txt の時間制約（{unknown_timing}）を確かめられないため巡回しません"
    elif delay > MAX_DELAY_S:
        why = f"robots.txt が {delay:g} 秒おきの取得を求めています（長すぎるので巡回しません）"
    if not why:
        return Verdict(True, "allowed", "", delay, mode, sitemaps, fetched)
    return Verdict(may, "denied", why, min(max(delay, FORCED_DELAY_S), MAX_DELAY_S) if may else delay, mode, sitemaps, fetched)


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
