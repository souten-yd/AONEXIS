"""サイトの robots.txt を見る関所。ページを読む・ファイルを保存する・ブラウザで開くの前に、どの道もここを 1 回通る。

- 既定では、サイトが機械での読み取りを断っている（robots.txt の Disallow）ページを読まない。設定「機械での読み取りを断っているサイトも読む」
  （`read_disallowed`。既定 切）を入にすると、robots.txt を見ずに通す。**ログイン・401/403/429・ロボット確認・内部アドレスの遮断・秘密の会話は
  別の検査で、この設定では何も変わらない**。
- Google の仕様に沿う最小の実装: User-agent のグループ選択（自分の名前 → `*`）、最長一致の規則（同じ長さなら Allow）、
  `*` と `$`。robots.txt が 4xx なら制限なし、5xx・通信の失敗は**拒否扱い**（確かめられないものは進まない）。
- 取得は egress（検査済みの IP）。結果は origin ごとに覚える（読めたら 1 時間、確かめられなかったら 1 分だけ）。
  同じ origin への同時の問い合わせは 1 回にまとめる（調査は同じサイトを何ページも並べて読む）。
- 対象外: 公式の API（GitHub・OpenAlex など）と RSS（機械が読むための入口）、管理者が許した LAN の機器、巡回（crawl_http。設定に関係なく必ず守る）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import string
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from app.security.offline import ExternalResearchBlocked, ensure_external_allowed
from app.web_collector import egress

logger = logging.getLogger("control_deck.web_collector.robots")

AGENT = "ControlDeck-WebCollector"
TIMEOUT_S = 5            # 1 サイトを確かめる時間（リダイレクトを含む）。ページを読む前の待ちなので短くする
TTL_S = 3600
RETRY_S = 60             # 確かめられなかった（5xx・通信の失敗）ことを覚える時間。一時的な不調を長く引きずらない
MAX_BYTES = 500_000      # これより後ろは読まない（Google の上限と同じ）
_CACHE_MAX = 300         # 覚える origin の数
_cache: dict[str, tuple[float, str | None, int]] = {}  # origin → (取得時刻, 本文 None=確かめられない, 状態)
_asking: dict[tuple, asyncio.Task] = {}                # 問い合わせ中（(event loop, origin, 方針) → task）

# 断った理由に添える、利用者への案内（チャット・Workflow・調査・保存が同じ文を出す）
HOW_TO_ALLOW = "設定の「機械での読み取りを断っているサイトも読む」（AI › 機能ごとの AI › 調査）を入にすると読めます"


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


def _norm(path: str) -> str:
    """日本語などを %XX にそろえる（URL と robots.txt のどちらかだけが %XX で書かれていても比べられるように）。"""
    return quote(path, safe=string.printable)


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


def allowed(text: str, path: str, agent: str = AGENT) -> bool:
    """robots.txt の本文に対して、path（クエリ付き）を取得してよいか。"""
    groups: list[tuple[list[str], list[tuple[bool, str]]]] = []
    agents: list[str] = []
    rules: list[tuple[bool, str]] = []
    reading_agents = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (x.strip() for x in line.split(":", 1))
        key = key.casefold()
        if key == "user-agent":
            if not reading_agents and (agents or rules):
                groups.append((agents, rules))
                agents, rules = [], []
            agents.append(value.casefold())
            reading_agents = True
        elif key in ("allow", "disallow"):
            reading_agents = False
            if value:  # 空の Disallow は何も禁じない
                rules.append((key == "allow", value))
    if agents or rules:
        groups.append((agents, rules))
    me, path = agent.casefold(), _norm(path)
    chosen = None
    for names, group_rules in groups:  # 自分の名前に当たるグループ（最も長い一致）を優先、無ければ *
        best = max((len(n) for n in names if n != "*" and n in me), default=-1)
        if best >= 0 and (chosen is None or best > chosen[0]):
            chosen = (best, group_rules)
    if chosen is None:
        chosen = next(((0, r) for n, r in groups if "*" in n), None)
    if chosen is None:
        return True
    verdict, length = True, -1
    for is_allow, pattern in chosen[1]:
        pattern = _norm(pattern)
        if _matches(pattern, path) and (len(pattern) > length or (len(pattern) == length and is_allow)):
            verdict, length = is_allow, len(pattern)
    return verdict


def _known(origin: str) -> tuple[float, str | None, int] | None:
    hit = _cache.get(origin)
    if hit is None or time.monotonic() - hit[0] > (RETRY_S if hit[1] is None else TTL_S):
        return None
    return hit


async def _ask(origin: str, policy: egress.Policy, timeout: float) -> tuple[float, str | None, int]:
    """robots.txt を取って覚える。最初の宛先が内部のアドレスなら EgressRejected（ページの取得と同じ扱いにするため、ここで丸めない）。"""
    body, status, url = None, 0, f"{origin}/robots.txt"
    try:
        async with asyncio.timeout(timeout), egress.guarded_client(timeout=timeout, policy=policy, headers={"User-Agent": AGENT}) as client:
            for hop in range(3):  # robots.txt のリダイレクトは 3 段まで（各段は検査される）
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
                        body = None if status >= 500 else bytes(got[:MAX_BYTES]).decode("utf-8-sig", errors="replace")
                        break
                except egress.EgressRejected:
                    if hop == 0:
                        raise
                    break       # robots.txt の移動先が内部のアドレス。確かめられない
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, OSError, ValueError) as exc:
        logger.info("robots.txt を確かめられません: %s（%s）", origin, type(exc).__name__)
        body = None
    hit = (time.monotonic(), body, status)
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


async def _look(origin: str, policy: egress.Policy, timeout: float) -> tuple[float, str | None, int]:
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


async def check(url: str, *, policy: egress.Policy | None = None, timeout: float = TIMEOUT_S) -> tuple[bool, str]:
    """(進んでよいか, 理由)。理由は断るときだけで、そのまま利用者へ見せられる文。
    秘密の会話は、設定に関係なく ExternalResearchBlocked。内部のアドレスは EgressRejected（設定が入のときはここでは見に行かないので、
    続く取得が通る同じ検査〔egress〕で止まる）。"""
    ensure_external_allowed("robots.txt の確認")
    policy = policy or egress.DEFAULT_POLICY
    parts = urlsplit(url)
    host = parts.hostname or ""
    if policy.allow_hosts or policy.allow_networks:      # 管理者が許した LAN の機器（NAS・ルーター）は、断っている外のサイトではない
        port = parts.port or (443 if parts.scheme == "https" else 80)
        if all(egress._is_lan(a) for a in await egress.resolve_public(host, port, policy)):  # noqa: SLF001
            return True, ""
    if await asyncio.to_thread(read_disallowed):
        return True, ""
    origin = f"{parts.scheme}://{parts.netloc.rpartition('@')[2].lower()}"
    _, body, _status = await _look(origin, policy, timeout)
    if body is None:
        return False, f"{host} の robots.txt を確かめられませんでした（サイトの一時的な不調など）。確かめられないサイトは読みません。少し待つか、{HOW_TO_ALLOW}"
    if allowed(body, (parts.path or "/") + (f"?{parts.query}" if parts.query else "")):
        return True, ""
    return False, f"{host} は、このページの機械での読み取りを断っています（robots.txt）。{HOW_TO_ALLOW}"
