"""調査（Deep Research）の試験が使い回す偽物: LLM・検索・ページの取得。外へは 1 度も出ない。

使い方:
    out = research("問い")                                   # しっかり・自動・Web だけで 1 本。out.result が戻り値、out.report が報告
    out = research("問い", llm=FakeLlm(chapter={"観点3": ""}), web=FakeWeb(refuse=["観点2"]), budget=rbud.LOCAL["standard"])
FakeLlm は、いまの流れの応答の形（計画の JSON・発見の JSON・「12.3 内容」の行・照合の「番号 判定 文の番号」）で答える。段ごとの返事は replies で差し替える。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from types import SimpleNamespace

from app.workflows import research_budget as rbud

QUESTION = "給湯機の選び方を広く見渡す"
ASPECTS = ["全体像", "仕組みと種類", "寒冷地での効率", "本体と工事の費用", "補助の制度", "故障と苦情"]
QUERIES = [f"給湯機 {a}" for a in ASPECTS]
OUTLINE = {"premises": [], "kinds": ["general"], "ja": ["ヒートポンプ給湯機 選び方", "電気温水器 比較 検討"], "en": ["heat pump water heater guide", "domestic hot water buying advice"],
           "phrases": ["heat pump water heater"], "aspects": [{"name": a, "query": q} for a, q in zip(ASPECTS, QUERIES)]}
PLAN = {"objective": QUESTION, "sub_questions": ASPECTS, "search_queries": QUERIES, "source_types": ["web"], "shape": "survey"}      # 確認済みの計画（plan_override）
CLOSING = "### 分からない事\n- 騒音の実測はこの一覧では分からなかった。\n\n### 次に掘る所\n- 給湯機の除霜が寒冷地の効率に与える影響を調べて"

LETTERS = "亜伊宇江緒加木久毛古佐之須世曽多知津天戸奈仁奴根乃波比不部保"


def name_of(text: str) -> str:
    """URL などから決まる、ほかと重ならない名前（数字を含まない）。"""
    return "".join(LETTERS[b % len(LETTERS)] for b in hashlib.sha256(text.encode()).digest()[:14])


def page_text(url: str) -> str:
    """そのページにしか無い文が並ぶ本文（800 字より長い）。"""
    name = name_of(url)
    return (f"{name}という機種は、貯湯タンクの湯を夜のうちに沸かす方式を採っている。" + f"{name}の取り付けは、別の業者が日程を決めてから行う決まりになっている。"
            + "".join(f"{name}の{part}については、販売店の資料に詳しい説明が載っている。" for part in ("外観の色", "配管の長さ", "点検の頻度", "音の大きさ", "設置の向き")) * 4)


def answer(reply, user: str) -> str:
    """決めておいた返事。関数なら依頼の文を渡し、例外なら投げる。"""
    reply = reply(user) if callable(reply) else reply
    if isinstance(reply, BaseException):
        raise reply
    return reply


def bullets(user: str, count: int = 2) -> str:
    """結論の返事: 渡された一覧の先頭の行を、そのまま番号付きの箇条書きにする。"""
    return "\n".join(f"- {text} [{n}]" for n, text in re.findall(r"(?m)^(\d+) (.+?)(?:（資料 \d+ 件）)?$", user.split("観点ごとの一覧:\n", 1)[1])[:count])


class FakeLlm:
    """段の名前: plan・discover・revise・scope・list・arrange・conclusion・next・seek・verify と、JSON の名前そのまま（compare_scope など）。
    replies: 段 → 返事の文字列・例外・関数(依頼の文) → 返事。chapter: 観点 → 返事か例外（一覧の章だけ）。slow: 段 → 秒。verdict: 主張の文 → 判定。
    words: 見つける段が選ぶ言葉 {"term", "what", "why", "query"}（資料の本文に出てこない言葉は、候補に無いので選ばれない）。"""

    def __init__(self, *, outline: dict | None = None, words: list[dict] = (), gaps: list[dict] = ({"aspect": 1, "query": "給湯機 騒音 実測"},), replies: dict | None = None,
                 chapter: dict | None = None, slow: dict | None = None, verdict=lambda claim: "S") -> None:
        self.outline, self.words, self.gaps = {**OUTLINE, **(outline or {})}, list(words), list(gaps)
        self.replies, self.chapter, self.slow, self.verdict = replies or {}, chapter or {}, slow or {}, verdict
        self.calls: list[tuple[str, str]] = []

    @staticmethod
    def kind_of(messages: list[dict], response_format: dict | None) -> str:
        name, system, user = (response_format or {}).get("name", ""), messages[0]["content"], messages[-1]["content"]
        if name:
            return {"research_outline": "plan", "research_discovery": "discover", "deep_research_plan": "revise"}.get(name, name)
        return ("verify" if "根拠の検査係" in system else "arrange" if "一覧を整える" in system else "list" if "\n観点: " in user
                else "next" if "### 次に掘る所" in user else "conclusion" if "調査の編集者" in system else "seek" if "資料を引き直す係" in system else "scope" if "資料を選ぶ係" in system else "other")

    def of(self, kind: str) -> list[str]:
        """その段の依頼の文（指示と本文）。"""
        return [text for k, text in self.calls if k == kind]

    async def __call__(self, messages: list[dict], *, max_tokens: int, response_format: dict | None = None) -> str:
        kind, user = self.kind_of(messages, response_format), messages[-1]["content"]
        self.calls.append((kind, "\n".join(m["content"] for m in messages)))
        await asyncio.sleep(self.slow.get(kind, 0))
        if kind in self.replies:
            return answer(self.replies[kind], user)
        return getattr(self, f"_{kind}", lambda _user: "{}")(user)

    def _plan(self, _user: str) -> str:
        return json.dumps(self.outline, ensure_ascii=False)

    def _discover(self, user: str) -> str:
        rows = [line for line in user.splitlines() if "サイト）" in line]
        words = [{**w, "name": w["term"], "id": int(row.split(".")[0])} for w in self.words for row in rows if f". {w['term']}" in row]
        return json.dumps({"words": words, "gaps": self.gaps}, ensure_ascii=False)

    def _list(self, user: str) -> str:
        """渡された資料ごとに、番号の付いた最初の文をそのまま 1 行にする。"""
        aspect = user.split("\n観点: ", 1)[1].split("\n", 1)[0]
        if aspect in self.chapter:
            return answer(self.chapter[aspect], user)
        first: dict[str, str] = {}
        for n, s, text in re.findall(r"(?m)^\[(\d+)\.(\d+)\] (.+)$", user.split("\n資料:\n", 1)[1]):
            first.setdefault(n, f"{n}.{s} {text}")
        return "\n".join(first.values())

    def _arrange(self, _user: str) -> str:
        return "同じ・外す行はありません"

    def _conclusion(self, user: str) -> str:
        return bullets(user)

    def _scope(self, _user: str) -> str:
        return "なし"

    def _seek(self, _user: str) -> str:
        return "1 なし"

    def _next(self, _user: str) -> str:
        return CLOSING

    def _verify(self, user: str) -> str:
        return "\n".join(f"{i} {self.verdict(text)} {point}" for i, text, point in re.findall(r"(?ms)^主張 (\d+): (.*?)\n根拠の文:\n.*?^\[(\d+\.\d+)\]", user))


class FakeWeb:
    """一般検索とページ。refuse: 断る検索語の一部（"all" なら全部）。urls: 検索語 → 返す URL（無ければ、検索語ごとに別のサイトを count 件）。
    wait・page_wait: 検索・ページが返るまでの秒。"""

    def __init__(self, *, refuse: list[str] | str = (), count: int = 6, urls=None, page=page_text, wait: float = 0, page_wait: float = 0) -> None:
        self.refuse, self.count, self.urls, self.page, self.wait, self.page_wait = refuse, count, urls, page, wait, page_wait
        self.queries: list[str] = []
        self.pages: list[str] = []

    async def search(self, query: str, limit: int) -> list[dict]:
        self.queries.append(query)
        number = len(self.queries)
        await asyncio.sleep(self.wait)
        if self.refuse == "all" or any(word in query for word in self.refuse):
            raise RuntimeError("HTTP 429")
        urls = self.urls(query) if self.urls else [f"https://site{number}x{i}.test/{i}" for i in range(self.count)]
        return [{"title": f"{query} の資料 {name_of(url)}", "url": url, "snippet": f"{query}の要約。"} for url in urls][:limit]

    async def read(self, url: str, _limit: int) -> str:
        self.pages.append(url)
        await asyncio.sleep(self.page_wait)
        return self.page(url)


async def nothing(*_args) -> list:
    return []


async def outside(*args, **_kwargs):
    raise AssertionError(f"外へ出ようとした: {args}")


def research(query: str = QUESTION, *, llm: FakeLlm | None = None, web: FakeWeb | None = None, **kwargs) -> SimpleNamespace:
    """調査を 1 本通す。戻り値: result（run_deep_research の戻り値）・report・research（記録）・events（段, 文, 詳しい値）・llm・web。"""
    from app.workflows.deep_research import run_deep_research

    llm, web, events = llm or FakeLlm(), web or FakeWeb(), []
    given = {"web_search": web.search, "page_fetch": web.read, "budget": rbud.TABLE["standard", "auto"], "requested_source_types": ["web"],
             "llm_parallel": 2, "progress": lambda phase, label, _round, details: events.append((phase, label, details)), **kwargs}
    result = asyncio.run(run_deep_research(query, complete=llm, **given))
    return SimpleNamespace(result=result, report=result.get("report", ""), research=result.get("research", {}), events=events, llm=llm, web=web)


def checked(items: list[tuple[str, list[int]]], sources: list[dict], llm=None, *, missing_sections: list[dict] | None = None, **options) -> dict:
    """書いた文 (文, 引く資料の番号) を、照合の段（research_check.Checker）だけに通す。戻り値は finish の結果（report・claims・gate・removed_numbers ほか）。llm が無ければ決まりだけで見る。"""
    from app.workflows.research_check import Checker

    async def go() -> dict:
        checker = Checker(sources, llm, **options)
        checker.add("観点", [(text, [(n, 0) for n in numbers]) for text, numbers in items])
        await checker.settle()
        return await checker.finish("## 観点ごとの一覧\n\n" + "\n".join(map(checker.line, checker.claims)), missing_sections=missing_sections)
    return asyncio.run(go())


def alone(plan):
    """資料 1 だけを、計画の最初の観点に渡す割り当て（ほかの観点には 1 件も回らない）。research_broad.write の groups に使う。"""
    from app.workflows.research_broad import Group

    return [Group(aspect, [1] if at == 0 else []) for at, aspect in enumerate(plan.sub_questions)]
