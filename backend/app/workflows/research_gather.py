"""流れ作業で集める（設計: docs/design-research-renewal.md §2.2 の 2）。

検索が 1 本返るたびに、そのページの取得を始める。検索の全部・取得の全部がそろうのを待たない。
- 締め切りは 3 つ: 検索 1 本ごと・ページ 1 つごと・段の全体。締め切りの後に返った物は捨てず、次の周の始めに受け取る。
- 同じページは 1 回だけ取る。検索語（観点）・検索元・ドメインが偏らないように、順番に読む。
- 通信はしない。検索と取得は、渡された関数だけを使う（秘密の会話・内部アドレスの守りは、その関数の側にある）。
  新しい検索と取得は、必ず collect() の中（呼び出し側のその時点の文脈）で始める。段が終わった後に、新しい通信を始めない。
"""
from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from collections import Counter, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from app.workflows.research_fetch import Attempt, Fetch, Page
from app.workflows.research_source_quality import registrable
from app.workflows.research_sources import OWN, Ask, SearchFrom

logger = logging.getLogger("control_deck.deep_research")

SEARCH_S = 8.0             # 検索 1 本を待つ秒
OWN_S = 60.0               # 手元の資料の検索 1 本を待つ秒（埋め込みのモデルの冷えた起動・大きいコード。ほかに聞く相手がいない）
PAGE_S = 5.0               # ページ 1 つを待つ秒（中央は 1 秒前後。過ぎた物は次の周で受け取る）
STAGE_S = 12.0             # 1 周の全体の秒
WEB_PARALLEL = 4           # 一般検索の同時数（相手に続けて投げすぎると、ロボット確認で断られる）
FETCH_PARALLEL = 16
FETCH_CHARS = 12_000       # 1 ページから受け取る字数
SNIPPET_CHARS = 12_000
PER_DOMAIN = 3             # 1 つの組織のドメインから本文を読むページの数（調査の全体で）
PAGE_CHARS = 300           # これより短い本文は、読めなかった物として扱う（「ブラウザを確認しています」などの画面）
SPARE = 1.5                # 読めないページの分、余計に試してよい倍率
ENOUGH = 0.9               # 頼んだページのこの割合が読めたら、残りの数ページと検索は待たずに次の周で受け取る
OLD_PAGES = 0.25           # その周の検索を待つ間に、前の周の読み残しを読んでよい割合
PAPER_SOURCES = ("openalex", "openalex_recent", "arxiv", "europepmc")      # 要旨が付いて返る検索元
LATE = "時間の上限"


@dataclass
class Round:
    """1 周の結果。秒は、その周の始めから。"""
    number: int
    new: int = 0                         # 新しく見つけた資料
    pages: int = 0                       # 本文を読めた数（前の周の遅れた分を含む）
    domains: int = 0                     # 本文を読めたドメインの数
    searches: int = 0
    failed: int = 0                      # 断られた・失敗した検索（遅れた物は含まない）
    late: int = 0                        # 締め切りまでに返らず、次の周へ回した検索とページ
    seconds: float = 0.0
    first_page_s: float | None = None    # 最初の本文が手に入った秒


@dataclass
class _Job:
    kind: str                            # search・page
    started: float
    round: int = 0
    ask: Ask | None = None
    record: dict | None = None
    key: str = ""
    late: bool = False


@dataclass
class _Read:
    attempts: list[Attempt] = field(default_factory=list)
    text: str = ""
    body: Attempt | None = None
    error: Exception | None = None


@dataclass
class Gatherer:
    """1 本の調査の間、使い回す。使い方:

        async with Gatherer(search, fetch, clock=clock, part=COLLECT_PART, emit=emit) as g:
            await g.collect(first_asks(outline, allowed), pages=32)
            …見つける…
            await g.collect(next_asks(…), pages=24)
        g.sources（見つけた順の資料）・g.texts（鍵 → 本文）・g.searches（頼んだ検索の記録）・g.limits（取得上の制限の文）
    """
    search: SearchFrom
    fetch: Fetch
    clock: Any = None                                # research_broad.Clock（全体の時間の上限）
    part: float = 1.0                                # 全体の時間のうち、集める段を終える時点
    emit: Callable[..., None] | None = None          # emit(種類, 文, 周, **詳しい値)
    allow: Callable[[], bool] | None = None          # 検索 1 本ごとの予算。False なら頼まない
    papers: int = 0                                  # 1 周に本文まで読む論文の数（0 = 要旨だけ）
    resolve: Callable[[str], Awaitable[list[str]]] | None = None      # DOI → 自由に読める本文の場所（検索元が場所を返さなかった論文に使う）
    pool: int = 240                                  # 集める候補の上限
    search_s: float = SEARCH_S
    page_s: float = PAGE_S
    web_parallel: int = WEB_PARALLEL
    fetch_parallel: int = FETCH_PARALLEL
    by_key: dict[str, dict] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=dict)
    searches: list[dict] = field(default_factory=list)
    limits: list[str] = field(default_factory=list)
    rounds: list[Round] = field(default_factory=list)
    _fetch_attempts: dict[str, list[Attempt]] = field(default_factory=dict, repr=False)
    _admitted_bodies: dict[str, Attempt] = field(default_factory=dict, repr=False)
    _jobs: dict[asyncio.Task, _Job] = field(default_factory=dict)
    _tried: set[str] = field(default_factory=set)
    _domains: Counter = field(default_factory=Counter)      # 本文を読んだ・読んでいるドメイン

    @property
    def sources(self) -> list[dict]:
        return list(self.by_key.values())

    @property
    def queries(self) -> list[str]:
        return [s["query"] for s in self.searches]

    async def __aenter__(self) -> "Gatherer":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        """まだ動いている検索と取得をやめる。"""
        jobs = list(self._jobs)
        self._jobs.clear()
        for task in jobs:
            task.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)

    def add(self, items: list[dict], ask: Ask, round_number: int = 0) -> int:
        """資料を足す（同じページは 1 つにまとめる）。利用者が渡した資料・問いの中の URL を先に入れるときにも使う。新しく入った数を返す。"""
        from app.workflows.deep_research import _normalize_source

        new, own = 0, ask.source in (*OWN, "provided")
        for rank, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            source = _normalize_source(item, "academic" if ask.source in PAPER_SOURCES else ask.source, ask.query)
            source["source"] = str(item.get("source") or ask.source)[:128]
            key = key_of(source)
            if not key:
                continue
            old = self.by_key.get(key)
            if old is not None:      # ほかの検索でも見つかった。長い方の抜き書きを残す
                old["found_by"] += 1
                old["ranks"][ask.aspect] = min(rank, old["ranks"].get(ask.aspect, rank))
                old["own"] = old["own"] or own
                if key not in self.texts and len(source["snippet"]) > len(old["snippet"]):
                    old["snippet"] = source["snippet"]
                continue
            if len(self.by_key) >= self.pool:
                break
            self.by_key[key] = {**source, "key": key, "asked": f"{ask.source}:{ask.query}", "aspect": ask.aspect, "round": round_number, "rank": rank, "found_by": 1, "ranks": {ask.aspect: rank},
                                "own": own}      # 手元の資料（中の言葉を、外への検索語に使わない）
            new += 1
        return new

    async def collect(self, asks: list[Ask], *, pages: int, stage_s: float = STAGE_S) -> Round:
        """1 周分を集める。pages は本文を読むページの数。頼んだ物が全部返るか、段の締め切りで戻る。
        ページがほぼそろえば、遅い数ページと残りの検索は待たない（裏で続け、次の周で受け取る）。"""
        now = time.monotonic
        begun, rnd = now(), Round(len(self.rounds) + 1)
        self.rounds.append(rnd)
        left = self.clock.left(self.part) if self.clock is not None else None
        if asks and all(a.source in OWN for a in asks):
            stage_s = max(stage_s, OWN_S)
        end = begun + (stage_s if left is None else max(0.0, min(stage_s, left)))
        waiting: deque[Ask] = deque(asks)
        turns: Counter = Counter()             # 検索語 → この周に読んだ数
        readers = sum(a.source not in PAPER_SOURCES for a in asks)      # 読むページを返す検索の数
        domains: set[str] = set()
        got = tried = 0                        # この周に頼んで読めた数・頼んだ数
        announced = 0
        old_left = math.ceil(pages * OLD_PAGES)      # この周の検索を待つ間に、前の周の読み残しを読む数

        def tell(kind: str, label: str, **details: Any) -> None:
            if self.emit:
                self.emit(kind, label, rnd.number, **details)

        def live(kind: str) -> list[_Job]:
            return [j for j in self._jobs.values() if j.kind == kind and not j.late]

        def absorb(task: asyncio.Task, job: _Job) -> None:
            nonlocal got
            error = "" if not task.cancelled() and task.exception() is None else LATE if task.cancelled() else _reason(task.exception())
            if job.kind == "search":
                job.record["failed"] = error
                if error:
                    rnd.failed += 1
                    self.limits.append(f"{job.ask.source}検索「{job.ask.query[:80]}」: {error}")
                else:
                    rnd.new += self.add(task.result() or [], job.ask, rnd.number)
                return
            source = self.by_key[job.key]
            read = _Read() if error else task.result()
            if read.attempts:
                self._fetch_attempts[job.key] = read.attempts
            if read.error is not None:
                error = _reason(read.error)
            if error:
                self.limits.append(f"本文取得「{source['url'][:120]}」: {error}")
            text = "" if error else read.text
            if len(text) >= PAGE_CHARS and len(text) > len(source["snippet"]):
                source["snippet"] = text[:SNIPPET_CHARS]
                self.texts[job.key] = text
                if read.body is not None:
                    self._admitted_bodies[job.key] = read.body
                if source["kind"] == "paper":
                    source["fulltext_from"] = "open_access"  # acquisition path, not an edition or original claim
                rnd.pages += 1
                got += job.round == rnd.number
                domains.add(_domain(source["url"]))
                if rnd.first_page_s is None:
                    rnd.first_page_s = round(now() - begun, 2)
            else:
                self._domains[_domain(source["url"])] -= 1      # 読めなかった分の枠は、同じドメインの別のページに返す

        def send(ask: Ask) -> None:
            if self.allow is not None and not self.allow():
                return
            record = {"provider": ask.source, "query": ask.query, "aspect": ask.aspect, "round": rnd.number, "failed": LATE}
            self.searches.append(record)
            rnd.searches += 1
            self._jobs[asyncio.ensure_future(self.search(ask.source, ask.query, ask.limit))] = _Job("search", now(), rnd.number, ask, record)

        def start_searches() -> None:
            for _ in range(len(waiting)):
                ask = waiting.popleft()
                if ask.source == "web" and sum(j.ask.source == "web" for j in live("search")) >= self.web_parallel:
                    waiting.append(ask)      # 順番はそのまま（回し終えると元の並び）
                    continue
                send(ask)

        def start_read(source: dict, job: _Job) -> None:
            # Late work may return its already-started result, not originate
            # another target lookup or request outside this collection window.
            def may_start() -> bool:
                return not job.late and now() < min(end, job.started + self._limit(job))
            self._jobs[asyncio.ensure_future(self._read(source, may_start=may_start))] = job

        def start_pages() -> None:
            nonlocal tried, old_left
            # 遅れているページは返る見込みがあるので、代わりを頼まない。読めなかったページの分だけ、代わりを頼む
            running = [j for j in self._jobs.values() if j.kind == "page" and j.round == rnd.number]
            # ページを返す検索が出そろうまでは、先に返った検索語だけで枠を使い切らない（遅い論文の検索は待たない）
            searching = any(a.source not in PAPER_SOURCES for a in [*waiting, *(j.ask for j in live("search"))])
            share = math.ceil(pages / max(1, readers)) + 1 if searching else len(self.by_key)
            while sum(not j.late for j in running) < self.fetch_parallel and got + len(running) < pages and tried < pages * SPARE:
                source = self._pick(turns, share, rnd.number, old_left if searching else pages)
                if source is None:
                    return
                self._tried.add(source["key"])
                self._domains[_domain(source["url"])] += 1
                turns[source["asked"]] += 1
                tried += 1
                old_left -= source["round"] < rnd.number
                job = _Job("page", now(), rnd.number, key=source["key"])
                start_read(source, job)
                running.append(job)

        def finish(done: set[asyncio.Task]) -> None:
            for task in done:
                absorb(task, self._jobs.pop(task))

        if asks:
            tell("search", f"{len(asks)}件の検索を並列実行", search_calls=len(self.searches) + len(asks))
        paper_left = self.papers
        finish({t for t in self._jobs if t.done()})      # 前の周に間に合わなかった物を先に受け取る
        while True:
            if now() < end:
                start_searches()
                start_pages()
                if paper_left and not waiting and not live("search"):
                    for source in self._papers()[:paper_left]:
                        self._tried.add(source["key"])
                        self._domains[_domain(source["url"])] += 1
                        start_read(source, _Job("page", now(), key=source["key"]))
                    paper_left = 0
                if tried and (not announced or (tried > announced and not live("search") and not waiting)):
                    announced = tried
                    tell("fetch", f"{tried}ページの本文を取得", pages=rnd.pages)
            active = {t: j for t, j in self._jobs.items() if not j.late}
            if not active or now() >= end:
                break
            if got and got >= pages * ENOUGH and not paper_left:
                for ask in waiting:      # 残りの検索は、間隔を空けて送る相手でも待たない。次の段の裏で続け、次の周で受け取る
                    send(ask)
                waiting.clear()
                break
            due = min(end, *(j.started + self._limit(j) for j in active.values()))
            done, _ = await asyncio.wait(self._jobs, timeout=max(0.0, due - now()), return_when=asyncio.FIRST_COMPLETED)
            finish(done)
            for task, job in self._jobs.items():
                if now() >= job.started + self._limit(job):
                    job.late = True      # 枠を空けて先へ進む。返ってくれば、この周の残りか次の周で受け取る
        for ask in waiting:      # 頼む前に段が終わった検索も「返っていない」と記録する（0 件と取り違えない）
            self.searches.append({"provider": ask.source, "query": ask.query, "aspect": ask.aspect, "round": rnd.number, "failed": LATE})
        for job in self._jobs.values():
            job.late = True
        if self.clock is not None and (self._jobs or waiting):
            self.clock.over(self.part)      # 全体の上限のために切ったなら、その印を残す
        rnd.late, rnd.domains, rnd.seconds = len(self._jobs) + len(waiting), len(domains), round(now() - begun, 2)
        return rnd

    def _limit(self, job: _Job) -> float:
        return self.page_s if job.kind == "page" else OWN_S if job.ask.source in OWN else self.search_s

    async def settle(self) -> None:
        """次の周が無いときに、裏で続いている検索を受け取る（周には数えない）。手元の資料の検索と、まだ 1 件も集まっていないときの全部の検索が相手。"""
        empty = not any(s["snippet"].strip() for s in self.by_key.values())
        left = [j for j in self._jobs.values() if j.kind == "search" and (empty or j.ask.source in OWN)]
        if not left:
            return
        for job in left:
            job.late, job.started = False, time.monotonic()
        await self.collect([], pages=0, stage_s=max(map(self._limit, left)))
        extra = self.rounds.pop()
        self.rounds[-1].new += extra.new
        self.rounds[-1].late = extra.late

    def _pick(self, turns: Counter, share: int, number: int, old_left: int) -> dict | None:
        """次に読むページ。この周で見つけた物を、検索語ごとに順番に、同じ順番の中では、まだ読んでいないドメイン・検索の並びの上から。
        前の周の読み残しは、この周の物が無いときだけ（old_left まで）。2 周目は、足りないと分かった事を調べる周なので、
        読み残しに枠を使うと、足りない観点のページがほとんど読まれない（2026-12-25 の測定で 24 ページ中 0〜3）。
        利用者が渡した資料と問いの中の URL（周 0）は、検索語とドメインの枠に数えず、先に読む。"""
        best, best_key = None, None
        for source in self.by_key.values():
            given, seen = not source["round"], self._domains[_domain(source["url"])]
            if source["key"] in self._tried or not _readable(source) or (not given and (turns[source["asked"]] >= share or seen >= PER_DOMAIN)):
                continue
            old = not given and source["round"] < number
            if old and old_left <= 0:
                continue
            order = (not given, old, turns[source["asked"]] + seen, -source["round"], source["rank"])
            if best_key is None or order < best_key:
                best, best_key = source, order
        return best

    def _papers(self) -> list[dict]:
        """本文を読む論文。取り先（OA の PDF・arXiv の版）の分かっている物を、新しい周・検索の並びの上から。その後に、DOI から取り先を引く物。"""
        found = [s for s in self.by_key.values() if s["kind"] == "paper" and s["key"] not in self._tried and (_targets(s) or (self.resolve and _doi(s)))]
        return sorted(found, key=lambda s: (not _targets(s), -s["round"], s["rank"]))

    async def _read(self, source: dict, *, may_start: Callable[[], bool]) -> _Read:
        """本文。論文は、取れなければ次の版へ（出版元の壁は回避しない）。"""
        read = _Read()
        urls = _targets(source)
        if not may_start():
            return _Read(error=TimeoutError(LATE))
        if not urls and self.resolve:
            urls = [u for u in await self.resolve(_doi(source)) if u.startswith(("http://", "https://"))][:3]
        # A nonempty landing page is not necessarily an admissible paper body.
        # Continue within the existing three-target cap until there is a text
        # collect() could actually adopt. Retain an earlier short success if
        # no alternate succeeds, rather than misreporting its fetch as failed.
        for url in urls:
            if not may_start():
                if not read.text:
                    read.error = TimeoutError(LATE)
                break
            try:
                result = await self.fetch(url, FETCH_CHARS)
                if isinstance(result, Page):
                    read.attempts.append(result.attempt)
                    if result.error is not None:
                        read.error = result.error
                    if result.text and len(result.text) > len(read.text):
                        read.text, read.body, read.error = result.text, result.attempt, None
                elif result:
                    # Legacy string callbacks remain usable without asserting fetch identity.
                    read.attempts.append(Attempt(url, "unverified_text", chars=len(result)))
                    if len(result) > len(read.text):
                        read.text, read.body, read.error = result, None, None
                else:
                    read.attempts.append(Attempt(url, "unavailable"))
            except Exception as exc:  # noqa: BLE001  次の版へ。全部だめなら最後の失敗を返す
                read.attempts.append(Attempt(url, type(exc).__name__))
                read.error = exc
            if read.text and (source["kind"] != "paper" or
                              (len(read.text) >= PAGE_CHARS and len(read.text) > len(source["snippet"]))):
                break
        if read.text:
            read.error = None
        return read


def key_of(source: dict) -> str:
    """同じページの鍵。www・http と https・追跡用の引数・末尾の / の違いは同じ。URL が無ければ題名と抜き書きの頭。"""
    from app.workflows.research_tools import _norm_url

    url = str(source.get("url") or "")
    if url:
        key = _norm_url(url)
        return key.replace("arxiv.org/pdf/", "arxiv.org/abs/").removesuffix(".pdf") if key.startswith("arxiv.org/") else key or url.strip()
    if not source.get("title"):
        return ""
    # 手元の資料は、同じ文書の別の所が同じ題名で返る。抜き書きの頭も見て、別の資料として扱う
    return "title:" + "".join(f"{source['title']}|{str(source.get('snippet') or '')[:120]}".casefold().split())[:300]


def _domain(url: str) -> str:
    return registrable((urlsplit(url).hostname or "").lower().removeprefix("www."))


def _readable(source: dict) -> bool:
    """本文を読みに行くページか。論文は要旨が付いている（本文は papers の枠で読む）。"""
    return source["kind"] != "paper" and source["url"].startswith(("http://", "https://"))


def _targets(source: dict) -> list[str]:
    if source["kind"] != "paper":
        return [source["url"]]
    meta = source.get("meta") or {}
    urls = [*(meta.get("oa_urls") or []), meta.get("pdf") or "", meta.get("oa") or ""]
    return [u for u in dict.fromkeys(map(str, urls)) if u.startswith(("http://", "https://"))][:3]


def _doi(source: dict) -> str:
    """論文の DOI（無ければ空）。"""
    found = re.search(r"10\.\d{4,9}/[^\s?#]+", f"{(source.get('meta') or {}).get('doi') or ''} {source['url']}")
    return found[0] if found else ""


def _reason(exc: BaseException | None) -> str:
    """失敗の理由の 1 行。利用者に見せてよいと決めてある文（検索の部品の失敗・サイトが断っている）だけ中身を出し、ほかは種類の名前。"""
    from app.web_collector.robots import RobotsDenied
    from app.workflows.external_search import SearchError
    from app.workflows.research_tools import SearchEngineError

    if isinstance(exc, (SearchError, SearchEngineError, RobotsDenied)):
        return " ".join(str(exc).split())[:240]
    return type(exc).__name__
